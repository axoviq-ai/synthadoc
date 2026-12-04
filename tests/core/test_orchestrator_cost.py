# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Tests that estimate_cost() is wired correctly through Orchestrator.query()
and Orchestrator._run_ingest() — verifying the cost flows from token counts
to the queue result, not just that the pricing function works in isolation."""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.config import Config, AgentsConfig, AgentConfig, CostConfig
from synthadoc.agents.query_agent import QueryResult
from synthadoc.agents.ingest_agent import IngestResult


def _cfg(provider: str = "anthropic", model: str = "claude-haiku-4-5-20251001") -> Config:
    return Config(agents=AgentsConfig(default=AgentConfig(provider=provider, model=model)))


def _mock_query_agent(input_tokens: int, output_tokens: int, answer: str = "ok"):
    mock_agent = MagicMock()
    mock_agent.run = AsyncMock(return_value=QueryResult(
        question="q",
        answer=answer,
        citations=[],
        tokens_used=input_tokens + output_tokens,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    ))
    return mock_agent


def _mock_ingest_agent(input_tokens: int, output_tokens: int):
    mock_agent = MagicMock()
    mock_agent.run = AsyncMock(return_value=IngestResult(
        source="test.md",
        pages_created=["page-a"],
        tokens_used=input_tokens + output_tokens,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=0.0,  # orchestrator must overwrite this
    ))
    return mock_agent


# ── Orchestrator.query() cost ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_orchestrator_query_records_nonzero_cost_for_known_model(tmp_wiki):
    """Orchestrator.query() must record a non-zero cost_usd for a known paid model."""
    cfg = _cfg("anthropic", "claude-haiku-4-5-20251001")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        mock_agent = _mock_query_agent(input_tokens=1000, output_tokens=500)
        recorded: dict = {}

        async def capture_record_query(**kwargs):
            recorded.update(kwargs)

        with patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent), \
             patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch.object(orch._audit, "record_query", side_effect=capture_record_query), \
             patch.object(orch._log, "log_query"):
            await orch.query("test question", owner="test:queue")

        assert "cost_usd" in recorded
        assert recorded["cost_usd"] > 0.0, "Known paid model must produce non-zero cost"
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_orchestrator_query_records_zero_cost_for_ollama(tmp_wiki):
    """Orchestrator.query() must record cost_usd=0.0 when provider is Ollama."""
    from synthadoc.providers.ollama import OllamaProvider
    cfg = _cfg("ollama", "llama3")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        mock_agent = _mock_query_agent(input_tokens=1000, output_tokens=500)
        recorded: dict = {}

        async def capture_record_query(**kwargs):
            recorded.update(kwargs)

        mock_ollama_provider = MagicMock(spec=OllamaProvider)

        with patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent), \
             patch("synthadoc.core.orchestrator.make_provider", return_value=mock_ollama_provider), \
             patch.object(orch._audit, "record_query", side_effect=capture_record_query), \
             patch.object(orch._log, "log_query"):
            await orch.query("test question", owner="test:queue")

        assert recorded["cost_usd"] == 0.0, "Ollama (local) must always record $0.00"
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_orchestrator_query_cost_scales_with_token_count(tmp_wiki):
    """Doubling the token count must double the recorded cost."""
    cfg = _cfg("anthropic", "claude-haiku-4-5-20251001")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        costs = []

        for multiplier in (1, 2):
            mock_agent = _mock_query_agent(
                input_tokens=1000 * multiplier,
                output_tokens=500 * multiplier,
            )
            recorded: dict = {}

            async def capture(**kwargs):
                recorded.update(kwargs)

            with patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent), \
                 patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
                 patch.object(orch._audit, "record_query", side_effect=capture), \
                 patch.object(orch._log, "log_query"):
                await orch.query("test question", owner="test:queue")

            costs.append(recorded["cost_usd"])

        assert abs(costs[1] - 2 * costs[0]) < 1e-9, "Cost must scale linearly with token count"
    finally:
        await orch.close()


# ── Orchestrator._run_ingest() cost ──────────────────────────────────────────
# _run_ingest() passes cost_usd to queue.complete(result={..., "cost_usd": ...}).
# We spy on queue.complete to assert the correct cost reaches it.

async def _run_and_capture_ingest_cost(orch, input_tokens: int, output_tokens: int) -> float:
    """Run _run_ingest with a mock agent and return the cost_usd passed to queue.complete."""
    mock_agent = _mock_ingest_agent(input_tokens=input_tokens, output_tokens=output_tokens)
    job_id = await orch._queue.enqueue("ingest", {"source": "test.md", "force": False}, submitter="test:queue")

    captured: dict = {}
    original_complete = orch._queue.complete

    async def spy_complete(jid, result=None):
        if result:
            captured.update(result)
        await original_complete(jid, result=result)

    with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
         patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent), \
         patch.object(orch._queue, "complete", side_effect=spy_complete):
        await orch._run_ingest(job_id, "test.md", auto_confirm=True, submitter="test:queue")

    return float(captured.get("cost_usd") or 0.0)


@pytest.mark.asyncio
async def test_orchestrator_ingest_sets_nonzero_cost_for_known_model(tmp_wiki):
    """_run_ingest() must pass cost_usd > 0 to queue.complete() for a paid model."""
    cfg = _cfg("anthropic", "claude-haiku-4-5-20251001")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        cost = await _run_and_capture_ingest_cost(orch, input_tokens=1000, output_tokens=500)
        assert cost is not None, "queue.complete() must be called with cost_usd"
        assert cost > 0.0, "Known paid model must produce non-zero ingest cost"
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_orchestrator_ingest_sets_zero_cost_for_ollama(tmp_wiki):
    """_run_ingest() must pass cost_usd=0.0 to queue.complete() for Ollama."""
    cfg = _cfg("ollama", "llama3")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        cost = await _run_and_capture_ingest_cost(orch, input_tokens=1000, output_tokens=500)
        assert cost == 0.0, "Ollama must record $0.00 ingest cost"
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_orchestrator_ingest_unknown_model_uses_fallback_nonzero(tmp_wiki):
    """Unknown model must use the conservative fallback rate, not silently report $0."""
    cfg = _cfg("openai", "some-future-model-not-in-table")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        cost = await _run_and_capture_ingest_cost(orch, input_tokens=1000, output_tokens=500)
        assert cost is not None
        assert cost > 0.0, "Unknown model must use fallback rate, not $0.00"
    finally:
        await orch.close()


# ── CostGuard wiring ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_guard_ingest_cost_hard_gate_fails_job_permanently(tmp_wiki):
    """Hard gate exceeded must permanently fail the job and record an audit event.

    Gate now fires pre-call: with hard_gate_usd=0.0001 and default max_source_chars=32000,
    the pre-call estimate (≈$0.018 on haiku) exceeds the limit before any LLM call.
    """
    from synthadoc.core.queue import JobStatus

    cfg = Config(
        agents=AgentsConfig(default=AgentConfig(provider="anthropic", model="claude-haiku-4-5-20251001")),
        cost=CostConfig(soft_warn_usd=0.0001, hard_gate_usd=0.0001),
    )
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()

    try:
        mock_agent = _mock_ingest_agent(input_tokens=10_000, output_tokens=5_000)
        job_id = await orch._queue.enqueue("ingest", {"source": "test.md", "force": False}, submitter="test:queue")

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent), \
             patch.object(orch._audit, "record_audit_event", new=AsyncMock()) as mock_audit:
            await orch._run_ingest(job_id, "test.md", auto_confirm=True, submitter="test:queue")

        dead = await orch._queue.list_jobs(status=JobStatus.DEAD)
        assert any(j.id == job_id for j in dead), "Hard gate must permanently fail the job"
        job = next(j for j in dead if j.id == job_id)
        assert "cost_gate_exceeded" in (job.error or "")
        mock_audit.assert_awaited_once()
        call_kwargs = mock_audit.call_args.kwargs
        assert call_kwargs["event"] == "cost_gate_exceeded"
        assert call_kwargs["metadata"]["source"] == "test.md"
        assert call_kwargs["metadata"]["cost_usd"] > 0
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_guard_ingest_cost_soft_warn_completes_normally(tmp_wiki, caplog):
    """Soft warn must not abort the job — it logs a warning and the job completes."""
    import logging
    from synthadoc.core.queue import JobStatus

    cfg = Config(
        agents=AgentsConfig(default=AgentConfig(provider="anthropic", model="claude-haiku-4-5-20251001")),
        cost=CostConfig(soft_warn_usd=0.0001, hard_gate_usd=999.0),
    )
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()

    try:
        mock_agent = _mock_ingest_agent(input_tokens=10_000, output_tokens=5_000)
        job_id = await orch._queue.enqueue("ingest", {"source": "test.md", "force": False}, submitter="test:queue")

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent), \
             caplog.at_level(logging.WARNING, logger="synthadoc.core.orchestrator"):
            await orch._run_ingest(job_id, "test.md", auto_confirm=True, submitter="test:queue")

        completed = await orch._queue.list_jobs(status=JobStatus.COMPLETED)
        assert any(j.id == job_id for j in completed), "Soft warn must not abort the job"
        assert any("soft_warn" in r.message for r in caplog.records), \
            "Soft warn must emit a logger.warning"
    finally:
        await orch.close()


# ── Pre-call cost gate ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pre_call_gate_blocks_ingest_agent_not_called(tmp_wiki):
    """Pre-call estimate must block the LLM call entirely when over hard_gate_usd.

    With hard_gate_usd=0.001 and default max_source_chars=32000 on haiku, the
    worst-case estimate (~$0.018) exceeds the limit before agent.ingest() runs.
    """
    from synthadoc.core.queue import JobStatus

    cfg = Config(
        agents=AgentsConfig(default=AgentConfig(provider="anthropic", model="claude-haiku-4-5-20251001")),
        cost=CostConfig(soft_warn_usd=0.0001, hard_gate_usd=0.001),
    )
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()

    try:
        mock_agent = _mock_ingest_agent(input_tokens=10_000, output_tokens=5_000)
        job_id = await orch._queue.enqueue("ingest", {"source": "test.md", "force": False}, submitter="test:queue")

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent), \
             patch.object(orch._audit, "record_audit_event", new=AsyncMock()) as mock_audit:
            await orch._run_ingest(job_id, "test.md", auto_confirm=True, submitter="test:queue")

        mock_agent.run.assert_not_awaited()

        dead = await orch._queue.list_jobs(status=JobStatus.DEAD)
        assert any(j.id == job_id for j in dead), "Pre-call gate must permanently fail the job"
        job = next(j for j in dead if j.id == job_id)
        assert "cost_gate_exceeded" in (job.error or "")

        mock_audit.assert_awaited_once()
        metadata = mock_audit.call_args.kwargs["metadata"]
        assert metadata["stage"] == "pre_call"
        assert metadata["cost_usd"] > 0
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_pre_call_gate_passes_and_ingest_runs_normally(tmp_wiki):
    """When hard_gate_usd is high enough for the pre-call estimate, ingest must proceed."""
    from synthadoc.core.queue import JobStatus

    cfg = Config(
        agents=AgentsConfig(default=AgentConfig(provider="anthropic", model="claude-haiku-4-5-20251001")),
        cost=CostConfig(soft_warn_usd=0.0001, hard_gate_usd=100.0),
    )
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()

    try:
        mock_agent = _mock_ingest_agent(input_tokens=1_000, output_tokens=500)
        job_id = await orch._queue.enqueue("ingest", {"source": "test.md", "force": False}, submitter="test:queue")

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent):
            await orch._run_ingest(job_id, "test.md", auto_confirm=True, submitter="test:queue")

        mock_agent.run.assert_awaited_once()
        completed = await orch._queue.list_jobs(status=JobStatus.COMPLETED)
        assert any(j.id == job_id for j in completed), "Job must complete when gate passes"
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_post_call_soft_warn_fires_but_does_not_abort_job(tmp_wiki, caplog):
    """After the hard gate was moved pre-call, the post-call check is soft-warn only:
    actual cost exceeding soft_warn_usd must log a warning but not abort the job."""
    import logging
    from synthadoc.core.queue import JobStatus

    # actual cost ≈ $0.035 on haiku (10k/5k tokens) will exceed soft_warn_usd=0.001;
    # hard_gate_usd=100.0 so the pre-call check passes.
    cfg = Config(
        agents=AgentsConfig(default=AgentConfig(provider="anthropic", model="claude-haiku-4-5-20251001")),
        cost=CostConfig(soft_warn_usd=0.001, hard_gate_usd=100.0),
    )
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()

    try:
        mock_agent = _mock_ingest_agent(input_tokens=10_000, output_tokens=5_000)
        job_id = await orch._queue.enqueue("ingest", {"source": "test.md", "force": False}, submitter="test:queue")

        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch("synthadoc.agents.ingest_agent.IngestAgent", return_value=mock_agent), \
             caplog.at_level(logging.WARNING, logger="synthadoc.core.orchestrator"):
            await orch._run_ingest(job_id, "test.md", auto_confirm=True, submitter="test:queue")

        completed = await orch._queue.list_jobs(status=JobStatus.COMPLETED)
        assert any(j.id == job_id for j in completed), "Soft warn must not abort the job"
        assert any("soft_warn" in r.message for r in caplog.records), \
            "Post-call soft warn must emit a logger.warning"
    finally:
        await orch.close()


# ── Orchestrator.query_stream() cost ─────────────────────────────────────────

def _make_streaming_query_agent(input_tokens: int, output_tokens: int):
    """Return a mock QueryAgent whose run_stream() emits a done event with token counts."""
    mock_agent = MagicMock()

    async def _run_stream(question, session_id=None, session_mode="POWER_USER", history=None):
        yield {"event": "token", "data": {"text": "ok"}}
        yield {"event": "done", "data": {
            "sub_questions_count": 1,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "tokens_used": input_tokens + output_tokens,
            "next_hints": [],
            "cacheable": False,
            "routing_warning": None,
        }}

    mock_agent.run_stream = _run_stream
    return mock_agent


@pytest.mark.asyncio
async def test_orchestrator_query_stream_records_nonzero_cost(tmp_wiki):
    """query_stream() must call record_query() with tokens > 0 and cost_usd > 0 for a paid model."""
    cfg = _cfg("anthropic", "claude-haiku-4-5-20251001")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        mock_agent = _make_streaming_query_agent(input_tokens=1000, output_tokens=500)
        recorded: dict = {}

        async def capture_record_query(**kwargs):
            recorded.update(kwargs)

        with patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent), \
             patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])), \
             patch.object(orch._audit, "record_query", side_effect=capture_record_query):
            async for _ in orch.query_stream("what is AI?", owner="test:queue"):
                pass

        assert recorded.get("tokens", 0) == 1500, "streaming must record real token count"
        assert recorded.get("cost_usd", 0.0) > 0.0, "streaming must record non-zero cost for paid model"
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_orchestrator_query_stream_records_zero_cost_for_ollama(tmp_wiki):
    """query_stream() must call record_query() with cost_usd=0.0 for Ollama (local)."""
    from synthadoc.providers.ollama import OllamaProvider
    cfg = _cfg("ollama", "llama3")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        mock_agent = _make_streaming_query_agent(input_tokens=1000, output_tokens=500)
        recorded: dict = {}

        async def capture_record_query(**kwargs):
            recorded.update(kwargs)

        mock_ollama_provider = MagicMock(spec=OllamaProvider)

        with patch("synthadoc.agents.query_agent.QueryAgent", return_value=mock_agent), \
             patch("synthadoc.core.orchestrator.make_provider", return_value=mock_ollama_provider), \
             patch.object(orch._audit, "record_query", side_effect=capture_record_query):
            async for _ in orch.query_stream("what is AI?", owner="test:queue"):
                pass

        assert recorded.get("tokens", 0) == 1500, "streaming must record real token count even for Ollama"
        assert recorded.get("cost_usd", 0.0) == 0.0, "Ollama (local) must record $0.00"
    finally:
        await orch.close()


# ── Permanent failure handling ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_run_ingest_file_not_found_marks_job_permanently_failed(tmp_wiki):
    """FileNotFoundError must mark a job dead immediately with no retry.

    A missing or corrupted source path can never succeed — retrying wastes
    quota and fills logs.  fail_permanent() must be called instead of fail().
    """
    cfg = _cfg()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        mock_provider = MagicMock()
        with patch("synthadoc.core.orchestrator.make_provider", return_value=mock_provider):
            with patch("synthadoc.agents.ingest_agent.IngestAgent.run",
                       new=AsyncMock(side_effect=FileNotFoundError("Source not found: /bad/path"))):
                with patch.object(orch._queue, "fail_permanent", new=AsyncMock()) as mock_perm:
                    with patch.object(orch._queue, "fail", new=AsyncMock()) as mock_fail:
                        await orch._run_ingest("job-1", "/bad/path", auto_confirm=True, submitter="test:queue")

        mock_perm.assert_awaited_once()
        mock_fail.assert_not_awaited()
    finally:
        await orch.close()


@pytest.mark.asyncio
async def test_run_ingest_transient_error_uses_retryable_fail(tmp_wiki):
    """Network timeouts must use fail() (retryable), not fail_permanent()."""
    import httpx
    cfg = _cfg()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        mock_provider = MagicMock()
        timeout_exc = httpx.ReadTimeout("timed out", request=MagicMock())
        with patch("synthadoc.core.orchestrator.make_provider", return_value=mock_provider):
            with patch("synthadoc.agents.ingest_agent.IngestAgent.run",
                       new=AsyncMock(side_effect=timeout_exc)):
                with patch.object(orch._queue, "fail_permanent", new=AsyncMock()) as mock_perm:
                    with patch.object(orch._queue, "fail", new=AsyncMock()) as mock_fail:
                        await orch._run_ingest("job-2", "https://example.com", auto_confirm=True, submitter="test:queue")

        mock_perm.assert_not_awaited()
        mock_fail.assert_awaited_once()
    finally:
        await orch.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("exc_factory", [
    lambda: __import__("synthadoc.security.ssrf", fromlist=["SsrfBlocked"]).SsrfBlocked(
        "internal.example -> 10.9.8.7: private"),
    lambda: __import__("synthadoc.security.ssrf", fromlist=["ResponseTooLarge"]).ResponseTooLarge(
        "decoded body exceeds 1024 bytes"),
])
async def test_run_ingest_blocked_url_is_a_permanent_failure_with_a_generic_message(
        tmp_wiki, exc_factory):
    """A blocked or oversized URL can never succeed on retry, and the stored job error
    (returned by GET /jobs) must not carry the resolved address or rule detail."""
    cfg = _cfg()
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    await orch.init()
    try:
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock()):
            with patch("synthadoc.agents.ingest_agent.IngestAgent.run",
                       new=AsyncMock(side_effect=exc_factory())):
                with patch.object(orch._queue, "fail_permanent", new=AsyncMock()) as mock_perm:
                    with patch.object(orch._queue, "fail", new=AsyncMock()) as mock_fail:
                        await orch._run_ingest("job-3", "http://internal.example/", auto_confirm=True, submitter="test:queue")

        mock_fail.assert_not_awaited()
        mock_perm.assert_awaited_once()
        stored = mock_perm.await_args.args[1]
        assert "10.9.8.7" not in stored and "1024" not in stored
    finally:
        await orch.close()
