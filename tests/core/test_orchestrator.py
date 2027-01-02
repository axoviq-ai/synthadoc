# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.config import load_config


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    """Build a minimal HTTPStatusError for testing."""
    request = httpx.Request("GET", "https://example.com/page")
    response = MagicMock(spec=httpx.Response)
    response.status_code = status_code
    return httpx.HTTPStatusError(
        message=f"{status_code}", request=request, response=response
    )


@pytest.mark.asyncio
async def test_orchestrator_init_creates_dbs(tmp_wiki):
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()):
        assert (tmp_wiki / ".synthadoc" / "jobs.db").exists()
        assert (tmp_wiki / ".synthadoc" / "audit.db").exists()
        assert (tmp_wiki / ".synthadoc" / "cache.db").exists()


@pytest.mark.asyncio
async def test_orchestrator_ingest_returns_job_id(tmp_wiki):
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        source = tmp_wiki / "raw_sources" / "test.md"
        source.write_text("# Test\nContent.", encoding="utf-8")
        with patch.object(orch, "_run_ingest", new=AsyncMock()):
            job_id = await orch.ingest(str(source), owner="test:queue")
        assert job_id


@pytest.mark.asyncio
async def test_query_stream_raises_provider_timeout_to_match_outer_deadline(tmp_wiki):
    """query_stream must pass min_timeout=timeout_seconds+30 to make_provider
    so the provider's own HTTP client timeout can never fire before the
    caller's outer deadline (http_server's asyncio.timeout_at) — otherwise a
    slow provider raises a raw exception instead of the clean "Query timed
    out" path. Reproduced live with local Ollama: CLI --timeout 500 still
    died at the provider's hardcoded 300s default."""
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        mock_agent = MagicMock()

        async def _fake_run_stream(*args, **kwargs):
            yield {"event": "done", "data": {}}
        mock_agent.run_stream = _fake_run_stream

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()) as mock_mp, \
             patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent):
            events = [evt async for evt in orch.query_stream("hi", timeout_seconds=500, owner="test:queue")]

        assert events == [{"event": "done", "data": {}}]
        _, kwargs = mock_mp.call_args
        assert kwargs.get("min_timeout") == 530


@pytest.mark.asyncio
async def test_query_stream_omits_provider_timeout_floor_when_no_outer_deadline(tmp_wiki):
    """timeout_seconds=0 (no outer deadline) must not force a min_timeout —
    the provider's own default (llm_timeout_seconds, or its own fallback)
    should apply unchanged."""
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        mock_agent = MagicMock()

        async def _fake_run_stream(*args, **kwargs):
            yield {"event": "done", "data": {}}
        mock_agent.run_stream = _fake_run_stream

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()) as mock_mp, \
             patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent):
            [evt async for evt in orch.query_stream("hi", timeout_seconds=0, owner="test:queue")]

        _, kwargs = mock_mp.call_args
        assert kwargs.get("min_timeout") is None


@pytest.mark.asyncio
async def test_run_ingest_http_404_skips_job(tmp_wiki):
    """A 404 response must skip the job immediately with no retry and no exception raised."""
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue("ingest", {"source": "https://example.com/gone", "force": False}, submitter="test:queue")

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(side_effect=_http_status_error(404))
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent):
            # Must NOT raise — the worker loop must continue cleanly
            await orch._run_ingest(job_id, "https://example.com/gone", auto_confirm=True, submitter="test:queue")

        from synthadoc.core.queue import JobStatus
        jobs = await orch._queue.list_jobs(status=JobStatus.SKIPPED)
        assert any(j.id == job_id for j in jobs)


@pytest.mark.asyncio
async def test_run_ingest_llm_skip_marks_job_skipped(tmp_wiki):
    """When IngestAgent returns result.skipped=True the job must be SKIPPED, not COMPLETED."""
    from synthadoc.agents.ingest_agent import IngestResult

    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue("ingest", {"source": "https://example.com/oos", "force": False}, submitter="test:queue")

        skipped_result = IngestResult(source="https://example.com/oos", skipped=True, skip_reason="out of scope (purpose.md)")
        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=skipped_result)
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent):
            await orch._run_ingest(job_id, "https://example.com/oos", auto_confirm=True, submitter="test:queue")

        from synthadoc.core.queue import JobStatus
        skipped = await orch._queue.list_jobs(status=JobStatus.SKIPPED)
        completed = await orch._queue.list_jobs(status=JobStatus.COMPLETED)
        assert any(j.id == job_id for j in skipped), "LLM-skipped job must have SKIPPED status"
        assert not any(j.id == job_id for j in completed), "LLM-skipped job must not be COMPLETED"


@pytest.mark.asyncio
async def test_run_ingest_http_5xx_retries_job(tmp_wiki):
    """A 5xx response must re-queue the job for retry (PENDING), not skip it."""
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue("ingest", {"source": "https://example.com/flaky", "force": False}, submitter="test:queue")

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(side_effect=_http_status_error(503))
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent):
            await orch._run_ingest(job_id, "https://example.com/flaky", auto_confirm=True, submitter="test:queue")

        from synthadoc.core.queue import JobStatus
        # fail() with retries remaining → status becomes PENDING again (re-queued for retry)
        pending_jobs = await orch._queue.list_jobs(status=JobStatus.PENDING)
        skipped_jobs = await orch._queue.list_jobs(status=JobStatus.SKIPPED)
        assert any(j.id == job_id for j in pending_jobs), "5xx job should be re-queued for retry"
        assert not any(j.id == job_id for j in skipped_jobs), "5xx job must not be skipped"


def _vector_orch(tmp_wiki, mode):
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.config import Config, AgentsConfig, AgentConfig, SearchConfig

    wiki_dir = tmp_wiki / "wiki"
    wiki_dir.mkdir(parents=True, exist_ok=True)
    (wiki_dir / "test-page.md").write_text(
        "---\ntitle: Test\ntags: []\nstatus: active\n"
        "confidence: high\ncreated: '2026-01-01'\nsources: []\n---\nContent here.",
        encoding="utf-8",
    )
    cfg = Config(
        agents=AgentsConfig(default=AgentConfig(provider="gemini", model="gemini-2.0-flash")),
        search=SearchConfig(vector=mode),
    )
    return Orchestrator(wiki_root=tmp_wiki, config=cfg)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [True, "auto"])
async def test_init_with_vectors_syncs_embeddings_in_background(tmp_wiki, mode):
    """init() opens embeddings.db and embeds existing pages in the background."""
    import numpy as np
    from unittest.mock import patch

    orch = _vector_orch(tmp_wiki, mode)
    fake = lambda texts: np.ones((len(texts), 4), dtype=np.float32) / 2
    with patch.dict("sys.modules", {"fastembed": MagicMock()}), \
         patch.object(orch._search, "_embed_texts", side_effect=fake):
        await orch.init()
        await orch._search.wait_for_embedding_sync()
    try:
        assert await orch._search._vector_store.text_hashes() != {}
        assert "test-page" in orch._search._page_slugs
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_init_without_vectors_never_embeds(tmp_wiki):
    from unittest.mock import patch

    orch = _vector_orch(tmp_wiki, False)
    with patch.object(orch._search, "_embed_texts") as embed:
        await orch.init()
        await orch._search.wait_for_embedding_sync()
    await orch.close()
    embed.assert_not_called()
    assert orch._search._vector_store is None


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [True, False])
async def test_init_hints_at_semantic_search_only_when_installed_but_off(tmp_wiki, caplog, installed):
    import logging
    from unittest.mock import patch

    orch = _vector_orch(tmp_wiki, False)
    with patch("synthadoc.core.orchestrator.fastembed_installed", return_value=installed), \
         caplog.at_level(logging.INFO, logger="synthadoc.core.orchestrator"):
        await orch.init()
    await orch.close()
    hinted = any("Semantic search is available but off" in r.message for r in caplog.records)
    assert hinted is installed


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [True, "auto"])
async def test_init_never_hints_when_vectors_are_requested(tmp_wiki, caplog, mode):
    import logging
    from unittest.mock import patch

    orch = _vector_orch(tmp_wiki, mode)
    with patch.dict("sys.modules", {"fastembed": None}), \
         patch("synthadoc.core.orchestrator.fastembed_installed", return_value=True), \
         caplog.at_level(logging.INFO, logger="synthadoc.core.orchestrator"):
        await orch.init()
    await orch.close()
    assert not any("available but off" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_wiki_epoch_starts_at_saved_plus_one(tmp_wiki):
    """init() must restore the saved epoch + 1 so epoch numbers never repeat across restarts."""
    from synthadoc.core.orchestrator import Orchestrator
    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        # Fresh db: saved=0 → startup sets epoch to 1
        assert orch._wiki_epoch == 1


@pytest.mark.asyncio
async def test_wiki_epoch_increments_on_successful_ingest(tmp_wiki):
    """_wiki_epoch must increment after a successful ingest job."""
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.ingest_agent import IngestResult
    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        epoch_at_start = orch._wiki_epoch  # 1 on fresh db

        job_id = await orch._queue.enqueue("ingest", {"source": "http://example.com", "force": False}, submitter="test:queue")
        mock_result = IngestResult(
            source="http://example.com",
            pages_created=["new-page"],
            pages_updated=[],
            pages_flagged=[],
            tokens_used=10,
            input_tokens=8,
            output_tokens=2,
            cost_usd=0.0,
            skipped=False,
            skip_reason="",
            child_sources=[],
        )
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
             patch("synthadoc.agents.ingest_agent.IngestAgent.run", new=AsyncMock(return_value=mock_result)):
            await orch._run_ingest(job_id, source="http://example.com", auto_confirm=True, submitter="test:queue")

        assert orch._wiki_epoch == epoch_at_start + 1


@pytest.mark.asyncio
async def test_wiki_epoch_does_not_increment_on_skipped_ingest(tmp_wiki):
    """_wiki_epoch must NOT increment when ingest is skipped."""
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.ingest_agent import IngestResult
    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        epoch_at_start = orch._wiki_epoch
        job_id = await orch._queue.enqueue("ingest", {"source": "http://example.com", "force": False}, submitter="test:queue")
        mock_result = IngestResult(
            source="http://example.com",
            pages_created=[],
            pages_updated=[],
            pages_flagged=[],
            tokens_used=0,
            input_tokens=0,
            output_tokens=0,
            cost_usd=0.0,
            skipped=True,
            skip_reason="already cached",
            child_sources=[],
        )
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
             patch("synthadoc.agents.ingest_agent.IngestAgent.run", new=AsyncMock(return_value=mock_result)):
            await orch._run_ingest(job_id, source="http://example.com", auto_confirm=True, submitter="test:queue")

        assert orch._wiki_epoch == epoch_at_start


@pytest.mark.asyncio
async def test_run_lint_passes_adversarial_false(tmp_wiki):
    """_run_lint() passes adversarial=False to LintAgent.run() when requested."""
    from synthadoc.config import load_config
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.lint_agent import LintReport

    cfg = load_config()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)

    # Create a LintReport-like object with all required fields
    lint_report = LintReport(
        adversarial_warnings=[],
    )

    captured_kwargs = {}

    async def fake_lint(self, **kwargs):
        captured_kwargs.update(kwargs)
        return lint_report

    # Mock LintAgent.lint, make_provider, and queue methods
    with patch("synthadoc.agents.lint_agent.LintAgent.run", new=fake_lint), \
         patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.complete = AsyncMock()
        mock_queue.fail = AsyncMock()
        mock_queue.fail_permanent = AsyncMock()
        await orch._run_lint("job-1", adversarial=False)

    assert captured_kwargs.get("adversarial") is False


@pytest.mark.asyncio
async def test_run_lint_includes_adversarial_gate_skipped_resolve_in_job_result(tmp_wiki):
    """The job result must surface gate-skipped slugs (issue #584 — the skip
    reason was collected on the report but never reached the job result)."""
    from synthadoc.config import load_config
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.lint_agent import LintReport

    cfg = load_config()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)

    lint_report = LintReport(
        adversarial_warnings=[],
        adversarial_gate_skipped_resolve=["flagged-page"],
    )

    async def fake_lint(self, **kwargs):
        return lint_report

    with patch("synthadoc.agents.lint_agent.LintAgent.run", new=fake_lint), \
         patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.complete = AsyncMock()
        mock_queue.fail = AsyncMock()
        mock_queue.fail_permanent = AsyncMock()
        await orch._run_lint("job-1")

    result = mock_queue.complete.call_args.kwargs["result"]
    assert result["adversarial_gate_skipped_resolve"] == ["flagged-page"]


@pytest.mark.asyncio
async def test_run_lint_logs_the_provider_that_runs_lint_and_adversarial(tmp_wiki, caplog):
    """Lint and the adversarial pass each log provider/model taken from the
    provider object that actually runs, not from the config."""
    import logging
    from types import SimpleNamespace
    from synthadoc.config import AgentConfig, load_config
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.lint_agent import LintReport

    orch = Orchestrator(wiki_root=tmp_wiki, config=load_config())

    def _provider_for(role, _cfg):
        cfg = {"lint": AgentConfig(provider="deepseek", model="deepseek-flash"),
               "adversarial": AgentConfig(provider="gemini", model="gemini-2.5-flash")}[role]
        return SimpleNamespace(_config=cfg)

    async def fake_run(self, **kwargs):
        return LintReport(adversarial_warnings=[])

    with caplog.at_level(logging.INFO, logger="synthadoc.core.orchestrator"), \
         patch("synthadoc.agents.lint_agent.LintAgent.run", new=fake_run), \
         patch("synthadoc.core.orchestrator.make_provider", side_effect=_provider_for), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.complete = AsyncMock()
        mock_queue.fail = AsyncMock()
        mock_queue.fail_permanent = AsyncMock()
        await orch._run_lint("job-1", adversarial=True)

    msgs = [r.getMessage() for r in caplog.records]
    assert any(m == "lint all — deepseek/deepseek-flash" for m in msgs), msgs
    assert any(m.startswith("Adversarial pass: gemini/gemini-2.5-flash") for m in msgs), msgs


@pytest.mark.asyncio
async def test_run_scaffold_excludes_meta_slugs_from_protected(tmp_wiki):
    """_run_scaffold() must not pass meta slugs (index, overview, purpose, dashboard, log)
    as protected_slugs — they must never appear as categorised content in the index."""
    from synthadoc.config import load_config
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
    from synthadoc.agents.scaffold_agent import ScaffoldResult

    cfg = load_config()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)

    # Create a mix of meta and real pages on disk
    wiki_dir = tmp_wiki / "wiki"
    for slug in ["overview", "purpose", "index", "dashboard", "real-topic"]:
        (wiki_dir / f"{slug}.md").write_text(f"# {slug}\n", encoding="utf-8")

    captured_slugs: list[str] = []

    async def fake_scaffold(self, domain, protected_slugs=None, port=7070, scope_text=""):
        captured_slugs.extend(protected_slugs or [])
        _agents = (
            "# AGENTS.md — Test Wiki\n\n## Domain Guidelines\n- Summarize.\n\n"
            "## Quick Reference\n| Action | Command |\n\n## Ingest\n\n## Query\n"
        )
        return ScaffoldResult(
            index_md=(
                f"---\ntitle: Index\nstatus: active\nconfidence: high\n"
                f"created: '2026-01-01'\n---\n\n# {domain} — Index\n\n"
                "## Topics\n\n- [[real-topic]]\n"
            ),
            agents_md=_agents,
            claude_md=_agents.replace("# AGENTS.md", "# CLAUDE.md", 1),
            gemini_md=_agents.replace("# AGENTS.md", "# GEMINI.md", 1),
            purpose_md=f"# Wiki Purpose — {domain}\n\n## Overview\n\nText.\n",
            dashboard_intro="A wiki.",
        )

    with patch("synthadoc.agents.scaffold_agent.ScaffoldAgent.run", new=fake_scaffold), \
         patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.complete = AsyncMock()
        mock_queue.fail = AsyncMock()
        mock_queue.fail_permanent = AsyncMock()
        await orch._run_scaffold("job-1", "TestDomain")

    for meta in LINT_SKIP_SLUGS:
        assert meta not in captured_slugs, (
            f"Meta slug '{meta}' must be filtered out of protected_slugs passed to scaffold"
        )
    assert "real-topic" in captured_slugs


@pytest.mark.asyncio
async def test_run_scaffold_daily_quota_exhausted_fails_permanent(tmp_wiki):
    """DailyQuotaExhaustedException in _run_scaffold must permanently fail the job (no retry)."""
    from synthadoc.errors import DailyQuotaExhaustedException

    cfg = load_config()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)

    exc = DailyQuotaExhaustedException(provider="anthropic")

    with patch("synthadoc.agents.scaffold_agent.ScaffoldAgent.run", new=AsyncMock(side_effect=exc)), \
         patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.fail_permanent = AsyncMock()
        mock_queue.fail = AsyncMock()
        await orch._run_scaffold("job-quota-daily", "TestDomain")

    mock_queue.fail_permanent.assert_awaited_once()
    mock_queue.fail.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_scaffold_coding_tool_quota_fails_permanent(tmp_wiki):
    """CodingToolQuotaExhaustedException in _run_scaffold must permanently fail the job (no retry)."""
    from synthadoc.errors import CodingToolQuotaExhaustedException

    cfg = load_config()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)

    exc = CodingToolQuotaExhaustedException("claude-code")

    with patch("synthadoc.agents.scaffold_agent.ScaffoldAgent.run", new=AsyncMock(side_effect=exc)), \
         patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.fail_permanent = AsyncMock()
        mock_queue.fail = AsyncMock()
        await orch._run_scaffold("job-quota-coding", "TestDomain")

    mock_queue.fail_permanent.assert_awaited_once()
    mock_queue.fail.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_block_domain_writes_unix_line_endings(tmp_wiki):
    """blocked_domains.json must pass newline="\\n" to write_text regardless of platform.

    A binary-mode read catches the symptom on Windows; the write_text spy
    catches a missing newline= argument on Linux/Mac where Python never
    produces CRLF anyway (so the byte check alone would always pass there).
    """
    import pathlib
    from synthadoc.errors import DomainBlockedException

    real_write_text = pathlib.Path.write_text
    calls: list = []

    def spy(self, data, *args, **kwargs):
        calls.append((args, kwargs))
        return real_write_text(self, data, *args, **kwargs)

    cfg = load_config()
    async with Orchestrator(wiki_root=tmp_wiki, config=cfg) as orch:
        exc = DomainBlockedException(domain="evil.com", url="https://evil.com/p", status_code=403)
        with patch("pathlib.Path.write_text", spy):
            await orch._auto_block_domain(exc)

    blocked_path = tmp_wiki / ".synthadoc" / "blocked_domains.json"
    assert blocked_path.exists()
    # Verify newline="\n" was passed on every write_text call
    for _, kwargs in calls:
        assert kwargs.get("newline") == "\n", "write_text called without newline='\\n'"
    # Also verify the on-disk bytes contain no CRLF
    assert b"\r\n" not in blocked_path.read_bytes()


# ── Blocked-domain pre-flight guard ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_ingest_skips_blocked_domain_without_network_call(tmp_wiki):
    """_run_ingest must skip a job immediately when the URL's domain is in blocked_domains.json.

    The skip must happen before any HTTP request so no tokens or network round-trips are
    wasted retrying a domain that was previously auto-blocked.
    """
    import json as _json
    from synthadoc.core.queue import JobStatus

    blocked_path = tmp_wiki / ".synthadoc" / "blocked_domains.json"
    blocked_path.write_text(_json.dumps(["blocked-example.com"]), encoding="utf-8")

    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue(
            "ingest", {"source": "https://blocked-example.com/article", "force": False},
            submitter="test:queue",
        )
        # Call _run_ingest directly (same pattern as other orchestrator tests).
        # make_provider must never be called because the guard fires before it.
        with patch("synthadoc.core.orchestrator.make_provider") as mock_provider:
            await orch._run_ingest(job_id, "https://blocked-example.com/article", auto_confirm=True, submitter="test:queue")
            mock_provider.assert_not_called()

        skipped = await orch._queue.list_jobs(status=JobStatus.SKIPPED)
        assert any(j.id == job_id for j in skipped), "Blocked-domain job must have SKIPPED status"
        job = next(j for j in skipped if j.id == job_id)
        assert "'blocked-example.com'" in (job.error or "")


@pytest.mark.asyncio
async def test_ingest_skips_subdomain_of_blocked_root_domain(tmp_wiki):
    """blocked_domains.json entry 'example.com' must block subdomains like 'en.example.com'.

    Motivation: auto-block stores the hostname that failed (e.g. 'en.wikipedia.org'), but
    users may also manually add a root domain ('wikipedia.org') to block all subdomains at
    once.  is_domain_blocked() handles subdomain matching; the pre-flight guard must use it.
    """
    import json as _json
    from synthadoc.core.queue import JobStatus

    blocked_path = tmp_wiki / ".synthadoc" / "blocked_domains.json"
    # Store only the root domain — the URL uses a subdomain
    blocked_path.write_text(_json.dumps(["example.com"]), encoding="utf-8")

    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue(
            "ingest", {"source": "https://en.example.com/article", "force": False},
            submitter="test:queue",
        )
        with patch("synthadoc.core.orchestrator.make_provider") as mock_provider:
            await orch._run_ingest(job_id, "https://en.example.com/article", auto_confirm=True, submitter="test:queue")
            mock_provider.assert_not_called()

        skipped = await orch._queue.list_jobs(status=JobStatus.SKIPPED)
        assert any(j.id == job_id for j in skipped), "Subdomain of blocked root must be SKIPPED"


# ── Epoch-change tests for lint and candidates promote ────────────────────────

@pytest.mark.asyncio
async def test_lint_increments_epoch(tmp_wiki):
    """Running lint must bump the wiki epoch so stale query cache answers are dropped."""
    from synthadoc.config import load_config
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.agents.lint_agent import LintReport

    cfg = load_config()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch._cache.init()
    await orch._queue.init(stale_pending_seconds=60)
    await orch._audit.init()
    # Simulate startup epoch restore
    saved = await orch._cache.get_saved_epoch()
    orch._wiki_epoch = saved + 1
    await orch._cache.save_epoch(orch._wiki_epoch)

    epoch_before_lint = orch._wiki_epoch

    lint_report = LintReport(adversarial_warnings=[])

    async def fake_lint(self, **kwargs):
        return lint_report

    with patch("synthadoc.agents.lint_agent.LintAgent.run", new=fake_lint), \
         patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()), \
         patch.object(orch, "_queue") as mock_queue:
        mock_queue.complete = AsyncMock()
        mock_queue.fail = AsyncMock()
        mock_queue.fail_permanent = AsyncMock()
        await orch._run_lint("job-lint", adversarial=False)

    assert orch._wiki_epoch == epoch_before_lint + 1, "lint must bump epoch"
    # Epoch must also be persisted so a restart after lint uses the new value
    persisted = await orch._cache.get_saved_epoch()
    assert persisted == orch._wiki_epoch
    await orch._cache.close()


@pytest.mark.asyncio
async def test_promote_increments_epoch(tmp_wiki):
    """Promoting a candidate page must bump the wiki epoch via wiki_changed()."""
    from synthadoc.core.orchestrator import Orchestrator

    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        epoch_before = orch._wiki_epoch
        await orch.wiki_changed()
        assert orch._wiki_epoch == epoch_before + 1
        persisted = await orch._cache.get_saved_epoch()
        assert persisted == orch._wiki_epoch


# ── [auth] enforce wired into the job queue's pending-job cap (step 8, 4.4) ──

@pytest.mark.asyncio
async def test_orchestrator_wires_auth_enforce_into_queue(tmp_wiki):
    """Orchestrator must pass [auth].enforce through to JobQueue — the cap (and
    QueueFull) silently never fires otherwise, regardless of the config setting."""
    cfg_off = load_config()
    cfg_off.auth.enforce = False
    async with Orchestrator(wiki_root=tmp_wiki, config=cfg_off) as orch:
        assert orch._queue._enforce is False

    cfg_on = load_config()
    cfg_on.auth.enforce = True
    async with Orchestrator(wiki_root=tmp_wiki, config=cfg_on) as orch:
        assert orch._queue._enforce is True


@pytest.mark.asyncio
async def test_orchestrator_cap_fires_end_to_end_when_enforce_on(tmp_wiki):
    """With [auth].enforce on, the 201st pending job from one submitter must be
    refused via orch.ingest() itself, not only at the JobQueue unit level."""
    from synthadoc.core.queue import QueueFull

    cfg_on = load_config()
    cfg_on.auth.enforce = True
    async with Orchestrator(wiki_root=tmp_wiki, config=cfg_on) as orch:
        for i in range(200):
            await orch.ingest(f"https://example.com/{i}", owner="api_key:busy")
        with pytest.raises(QueueFull):
            await orch.ingest("https://example.com/200", owner="api_key:busy")


@pytest.mark.asyncio
async def test_tls_failure_skips_the_job_with_the_reason_and_does_not_block_the_domain(tmp_wiki):
    """Retrying cannot fix a certificate, and the site has not refused us."""
    from synthadoc.core.queue import JobStatus
    from synthadoc.errors import TlsConnectionError

    url = "https://intranet.example/page"
    error = TlsConnectionError(url, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue(
            "ingest", {"source": url, "force": False}, submitter="test:queue")
        with patch("synthadoc.core.orchestrator.make_provider"), \
             patch("synthadoc.agents.ingest_agent.IngestAgent.run", new=AsyncMock(side_effect=error)):
            await orch._run_ingest(job_id, url, auto_confirm=True, submitter="test:queue")
        job = next(j for j in await orch._queue.list_jobs(status=JobStatus.SKIPPED) if j.id == job_id)

    assert "certificate verification failed" in job.error
    assert not (tmp_wiki / ".synthadoc" / "blocked_domains.json").exists()


@pytest.mark.asyncio
async def test_missing_transcript_skips_the_job_with_the_reason(tmp_wiki):
    from synthadoc.core.queue import JobStatus
    from synthadoc.errors import TranscriptUnavailableError

    url = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    error = TranscriptUnavailableError(url, "the video is private or deleted")
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue(
            "ingest", {"source": url, "force": False}, submitter="test:queue")
        with patch("synthadoc.core.orchestrator.make_provider"), \
             patch("synthadoc.agents.ingest_agent.IngestAgent.run", new=AsyncMock(side_effect=error)):
            await orch._run_ingest(job_id, url, auto_confirm=True, submitter="test:queue")
        job = next(j for j in await orch._queue.list_jobs(status=JobStatus.SKIPPED) if j.id == job_id)

    assert "private or deleted" in job.error


@pytest.mark.asyncio
async def test_blocked_site_job_says_future_urls_are_skipped(tmp_wiki):
    """Only Synthadoc keeps a blocklist, so only Synthadoc may promise to skip the domain."""
    from synthadoc.core.queue import JobStatus
    from synthadoc.errors import DomainBlockedException

    url = "https://walled.example/page"
    error = DomainBlockedException(domain="walled.example", url=url, status_code=403)
    assert "skipped" not in str(error).lower()
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue(
            "ingest", {"source": url, "force": False}, submitter="test:queue")
        with patch("synthadoc.core.orchestrator.make_provider"), \
             patch("synthadoc.agents.ingest_agent.IngestAgent.run", new=AsyncMock(side_effect=error)):
            await orch._run_ingest(job_id, url, auto_confirm=True, submitter="test:queue")
        job = next(j for j in await orch._queue.list_jobs(status=JobStatus.SKIPPED) if j.id == job_id)

    assert "ERR-SKILL-003" in job.error
    assert "Future URLs from this domain will be skipped" in job.error


_SECRET_WARNING = ("source URL carries secret parameter(s): token. "
                   "It is stored as given and shown masked.")


async def _run_url_job(orch, url, *, via_children=False):
    from synthadoc.agents.ingest_agent import IngestResult
    from synthadoc.core.queue import JobStatus
    if via_children:
        job_id = (await orch._queue.enqueue_many(
            "ingest", [{"source": url, "force": False}], submitter="test:queue"))[0]
    else:
        job_id = await orch._queue.enqueue(
            "ingest", {"source": url, "force": False}, submitter="test:queue")
    with patch("synthadoc.core.orchestrator.make_provider"), \
         patch("synthadoc.agents.ingest_agent.IngestAgent.run",
               new=AsyncMock(return_value=IngestResult(source=url))):
        await orch._run_ingest(job_id, url, auto_confirm=True, submitter="test:queue")
    return next(j for j in await orch._queue.list_jobs(status=JobStatus.COMPLETED)
                if j.id == job_id)


@pytest.mark.asyncio
async def test_run_ingest_records_and_logs_secret_parameter_warning(tmp_wiki, caplog):
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        with caplog.at_level("WARNING"):
            job = await _run_url_job(orch, "https://example.com/p?token=CANARY")
    assert job.result["warnings"] == [_SECRET_WARNING]
    logged = [r.getMessage() for r in caplog.records if "token" in r.getMessage()]
    assert logged and all("CANARY" not in m for m in logged)


@pytest.mark.asyncio
async def test_run_ingest_without_secret_has_no_warnings_key(tmp_wiki):
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job = await _run_url_job(orch, "https://example.com/p")
    assert "warnings" not in job.result


@pytest.mark.asyncio
async def test_child_jobs_warn_when_they_run(tmp_wiki):
    """Web-search and manifest children never pass through /jobs/ingest."""
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job = await _run_url_job(orch, "https://example.com/p?token=x", via_children=True)
    assert job.result["warnings"] == [_SECRET_WARNING]
