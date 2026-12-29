# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import asyncio

import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, MagicMock, patch

from synthadoc.storage.log import AuditDB


def test_health(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        assert client.get("/health").json()["status"] == "ok"


def test_status_returns_page_count(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        data = client.get("/status").json()
    assert "pages" in data


def test_status_names_the_product_and_version(tmp_wiki):
    import synthadoc
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        data = client.get("/status").json()
    assert data["product"] == "Synthadoc"
    assert data["version"] == synthadoc.__version__


def test_query_endpoint(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    from synthadoc.agents.query_agent import QueryResult
    app = create_app(wiki_root=tmp_wiki)
    mock = QueryResult(question="q", answer="answer", citations=["p1"])
    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(return_value=mock)):
        with TestClient(app) as client:
            resp = client.post("/query", json={"question": "What is AI?"})
    assert resp.json()["answer"] == "answer"


def test_ingest_endpoint_returns_job_id(tmp_wiki):
    """POST /jobs/ingest enqueues a job and returns its ID."""
    from synthadoc.integration.http_server import create_app
    app = create_app(wiki_root=tmp_wiki)
    # The endpoint calls queue.enqueue(), not orch.ingest() directly
    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(return_value="job-abc")):
        with TestClient(app) as client:
            resp = client.post("/jobs/ingest", json={"source": "paper.pdf"})
    assert resp.status_code == 200
    assert resp.json()["job_id"] == "job-abc"


def test_enqueue_warns_about_secret_parameters(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.enqueue", new=AsyncMock(return_value="job-w")):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/ingest",
                               json={"source": "https://example.com/p?api_key=CANARY"})
    assert resp.status_code == 200
    assert resp.json()["warnings"] == [
        "source URL carries secret parameter(s): api_key. It is stored as given and shown masked."]
    assert "CANARY" not in resp.text


def test_enqueue_without_secret_keeps_the_old_shape(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.enqueue", new=AsyncMock(return_value="job-p")):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/ingest", json={"source": "https://example.com/p"})
    assert resp.json() == {"job_id": "job-p"}


def test_enqueue_malformed_url_is_never_a_server_error(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.enqueue", new=AsyncMock(return_value="job-m")):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/ingest", json={"source": "http://[bad"})
    assert resp.status_code < 500
    assert "warnings" not in resp.json()


def test_lint_report_shows_contradictions_and_orphans(tmp_wiki):
    """GET /lint/report reads wiki files and returns contradicted pages and orphans."""
    wiki_dir = tmp_wiki / "wiki"
    # A page marked contradicted in its frontmatter
    (wiki_dir / "conflicted-page.md").write_text(
        "---\nstatus: contradicted\n---\n# Conflicted Page\n",
        encoding="utf-8",
    )
    # An orphan page — no other page links to it
    (wiki_dir / "orphan-page.md").write_text(
        "---\nstatus: active\ntags: [test]\n---\n# Orphan Page\n",
        encoding="utf-8",
    )
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lint/report")
    assert resp.status_code == 200
    data = resp.json()
    assert "conflicted-page" in data["contradictions"]
    assert "orphan-page" in data["orphans"]


def test_query_empty_question_returns_422(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/query", json={"question": ""})
    assert resp.status_code == 422


def test_ingest_url_not_mangled_to_file_path(tmp_wiki):
    """POST /jobs/ingest with an http URL must not be resolved as a local path."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(return_value="job-url")) as mock_enqueue:
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/ingest", json={"source": "https://example.com/article"})
    assert resp.status_code == 200
    queued_source = mock_enqueue.call_args[0][1]["source"]
    assert queued_source == "https://example.com/article"
    assert str(tmp_wiki) not in queued_source


def test_ingest_backslash_url_is_normalised_not_path_resolved(tmp_wiki):
    """POST /jobs/ingest with a Windows backslash URL must store a clean https:// URL.

    Users sometimes paste URLs as https:\\example.com\\path (backslashes).
    The endpoint must normalise these to forward slashes and NOT prepend the
    wiki root — otherwise the stored source becomes an unresolvable local path.
    """
    from synthadoc.integration.http_server import create_app
    backslash_url = r"https:\example.com\collections\page"
    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(return_value="job-bs")) as mock_enqueue:
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/ingest", json={"source": backslash_url})
    assert resp.status_code == 200
    queued_source = mock_enqueue.call_args[0][1]["source"]
    assert queued_source == "https://example.com/collections/page"
    assert str(tmp_wiki) not in queued_source


def _make_job(job_id: str, status, retries: int = 0, error: str = ""):
    from synthadoc.core.queue import Job
    return Job(id=job_id, operation="ingest", payload={},
               status=status, retries=retries, error=error)


def test_retry_job_endpoint(tmp_wiki):
    """POST /jobs/{id}/retry on a FAILED job resets it to pending."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("fail-1", JobStatus.FAILED, error="server restarted")
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/fail-1/retry")
    assert resp.status_code == 200
    body = resp.json()
    assert body["retried"] == "fail-1"
    assert "warning" not in body
    mock_retry.assert_awaited_once_with("fail-1")


def test_retry_cancelled_job_returns_200(tmp_wiki):
    """POST /jobs/{id}/retry on a CANCELLED job must succeed with no warning."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("cancel-1", JobStatus.CANCELLED)
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/cancel-1/retry")
    assert resp.status_code == 200
    assert "warning" not in resp.json()
    mock_retry.assert_awaited_once_with("cancel-1")


def test_retry_skipped_job_returns_200_with_warning(tmp_wiki):
    """POST /jobs/{id}/retry on a SKIPPED job must succeed but include a warning."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("skip-1", JobStatus.SKIPPED)
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/skip-1/retry")
    assert resp.status_code == 200
    body = resp.json()
    assert body["retried"] == "skip-1"
    assert "warning" in body
    assert "skipped" in body["warning"].lower()
    mock_retry.assert_awaited_once_with("skip-1")


def test_retry_dead_job_returns_409(tmp_wiki):
    """POST /jobs/{id}/retry on a DEAD job must return 409."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("dead-1", JobStatus.DEAD, retries=3, error="timed out after 600s")
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/dead-1/retry")
    assert resp.status_code == 409
    mock_retry.assert_not_awaited()


def test_retry_completed_job_returns_409(tmp_wiki):
    """POST /jobs/{id}/retry on a COMPLETED job must return 409 — would cause duplicate ingest."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("done-1", JobStatus.COMPLETED)
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/done-1/retry")
    assert resp.status_code == 409
    assert "duplicate" in resp.json()["detail"].lower()
    mock_retry.assert_not_awaited()


def test_retry_in_progress_job_returns_409(tmp_wiki):
    """POST /jobs/{id}/retry on an IN_PROGRESS job must return 409 — would cause concurrent double-execution."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("running-1", JobStatus.IN_PROGRESS)
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/running-1/retry")
    assert resp.status_code == 409
    assert "running" in resp.json()["detail"].lower()
    mock_retry.assert_not_awaited()


def test_retry_pending_job_returns_409(tmp_wiki):
    """POST /jobs/{id}/retry on a PENDING job must return 409 — already queued."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import JobStatus
    fake_job = _make_job("pend-1", JobStatus.PENDING)
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/pend-1/retry")
    assert resp.status_code == 409
    assert "pending" in resp.json()["detail"].lower()
    mock_retry.assert_not_awaited()


def test_retry_nonexistent_job_returns_404(tmp_wiki):
    """POST /jobs/{id}/retry on an unknown job ID must return 404."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=None)):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/ghost-1/retry")
    assert resp.status_code == 404


def test_retry_unknown_status_returns_409(tmp_wiki):
    """_assert_job_retryable else branch: an unrecognised status produces a 409 with a generic message."""
    from synthadoc.integration.http_server import create_app
    fake_job = _make_job("weird-1", "future_unknown_status")
    with patch("synthadoc.core.queue.JobQueue.get_job", new=AsyncMock(return_value=fake_job)):
        with patch("synthadoc.core.queue.JobQueue.retry", new=AsyncMock()) as mock_retry:
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.post("/jobs/weird-1/retry")
    assert resp.status_code == 409
    assert "cannot be retried" in resp.json()["detail"].lower()
    mock_retry.assert_not_awaited()


def test_audit_queries_returns_empty_initially(tmp_wiki):
    """GET /audit/queries must return an empty list before any queries are made."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/audit/queries")
    assert resp.status_code == 200
    data = resp.json()
    assert data["records"] == []
    assert data["total"] == 0


def test_audit_queries_returns_recorded_data(tmp_wiki):
    """GET /audit/queries must return records after queries have been made."""
    from synthadoc.integration.http_server import create_app
    # Pre-populate the DB file before the server starts so it shares the record
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.record_query(
        question="What is Moore's Law?", sub_questions_count=1,
        tokens=125, cost_usd=0.0004,
    ))
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/audit/queries")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["records"][0]["question"] == "What is Moore's Law?"


def test_query_stream_records_audit_entry(tmp_wiki):
    """GET /query/stream must write a record to audit.db when the done event fires.

    Mocks QueryAgent.run_stream (not Orchestrator.query_stream) so the real
    orchestrator wiring — including the record_query call — executes.
    """
    from fastapi.testclient import TestClient
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.log import AuditDB

    async def _fake_run_stream(self, question, **kwargs):
        yield {"event": "status", "data": {"phase": "retrieving"}}
        yield {"event": "token", "data": {"text": "Bell Labs invented the transistor."}}
        yield {"event": "citations", "data": {"citations": []}}
        yield {"event": "done", "data": {
            "next_hints": [], "cacheable": False,
            "routing_warning": None, "sub_questions_count": 2,
        }}

    with patch("synthadoc.agents.query_agent.QueryAgent.run_stream", new=_fake_run_stream):
        with patch("synthadoc.core.orchestrator.make_provider", return_value=MagicMock(spec=[])):
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.get("/query/stream?q=Who+invented+the+transistor")

    assert resp.status_code == 200

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    records = asyncio.run(_fetch_queries(db))
    assert len(records) == 1
    assert records[0]["question"] == "Who invented the transistor"
    assert records[0]["sub_questions_count"] == 2


async def _fetch_queries(db):
    await db.init()
    records, _ = await db.list_queries(limit=10)
    return records


def test_query_post_provider_unavailable_returns_502(tmp_wiki):
    """If the LLM provider raises a connection error, POST /query must return 502."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(side_effect=Exception("Connection refused"))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/query", json={"question": "What is Moore's Law?"})
    assert resp.status_code == 502
    assert "unavailable" in resp.json()["detail"].lower()


def test_query_get_provider_unavailable_returns_502(tmp_wiki):
    """If the LLM provider raises, GET /query must also return 502."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(side_effect=Exception("timeout"))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/query", params={"q": "test"})
    assert resp.status_code == 502
    assert "unavailable" in resp.json()["detail"].lower()


def test_retry_job_not_found(tmp_wiki):
    """POST /jobs/{id}/retry returns 404 for unknown job IDs."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.list_jobs",
               new=AsyncMock(return_value=[])):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/nonexistent/retry")
    assert resp.status_code == 404


def test_purge_jobs_endpoint(tmp_wiki):
    """DELETE /jobs?older_than=N returns the count of purged jobs."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.purge",
               new=AsyncMock(return_value=5)) as mock_purge:
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.delete("/jobs?older_than=3")
    assert resp.status_code == 200
    assert resp.json()["purged"] == 5
    assert resp.json()["older_than_days"] == 3
    mock_purge.assert_awaited_once_with(older_than_days=3)


def test_scaffold_endpoint_enqueues_job(tmp_wiki):
    """POST /jobs/scaffold enqueues a scaffold job and returns its ID."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(return_value="scaf-01")) as mock_enqueue:
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/scaffold", json={"domain": "Canadian tax law"})
    assert resp.status_code == 200
    assert resp.json()["job_id"] == "scaf-01"
    mock_enqueue.assert_awaited_once_with(
        "scaffold", {"domain": "Canadian tax law"}, submitter="local:local")


# ── QueueFull → 429 at every one of the 5 HTTP enqueue routes (step 8, 4.4) ──

@pytest.mark.parametrize("method,path,body", [
    ("post", "/jobs/ingest", {"source": "https://example.com/doc"}),
    ("post", "/jobs/lint", {}),
    ("post", "/jobs/scaffold", {"domain": "tax law"}),
    ("post", "/audit/citations/faithfulness", {}),
])
def test_queue_full_maps_to_429_on_every_http_route(tmp_wiki, method, path, body):
    """Every HTTP route that enqueues a job must turn QueueFull into a 429, not a 500."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import QueueFull

    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(side_effect=QueueFull("local:local"))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = getattr(client, method)(path, json=body)
    assert resp.status_code == 429


def test_queue_full_maps_to_429_on_agent_ingest_route(tmp_wiki):
    """/ingest (the agentic-tool ingest route) must also turn QueueFull into a 429."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import QueueFull

    source = tmp_wiki / "raw_sources" / "doc.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("content", encoding="utf-8")
    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(side_effect=QueueFull("local:local"))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/ingest", json={"source_path": str(source)})
    assert resp.status_code == 429


def test_scaffold_endpoint_rejects_empty_domain(tmp_wiki):
    """POST /jobs/scaffold with an empty domain returns 422."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/jobs/scaffold", json={"domain": ""})
    assert resp.status_code == 422


def test_audit_history_endpoint(tmp_wiki):
    """GET /audit/history returns ingest records."""
    from synthadoc.integration.http_server import create_app
    fake_records = [
        {"source_path": "paper.pdf", "wiki_page": "ai-basics",
         "tokens": 500, "cost_usd": 0.001, "ingested_at": "2026-04-17T10:00:00"}
    ]
    with patch("synthadoc.storage.log.AuditDB.list_ingests",
               new=AsyncMock(return_value=(fake_records, len(fake_records)))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/audit/history?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["records"][0]["wiki_page"] == "ai-basics"


def test_audit_costs_endpoint(tmp_wiki):
    """GET /audit/costs returns cost summary."""
    from synthadoc.integration.http_server import create_app
    fake_summary = {"total_tokens": 1200, "total_cost_usd": 0.0024, "daily": []}
    with patch("synthadoc.storage.log.AuditDB.cost_summary",
               new=AsyncMock(return_value=fake_summary)):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/audit/costs?days=7")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_tokens"] == 1200
    assert data["total_cost_usd"] == pytest.approx(0.0024)


def test_query_response_includes_knowledge_gap_fields(tmp_wiki):
    """GET /query must include knowledge_gap and suggested_searches in response."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.agents.query_agent import QueryResult
    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(return_value=QueryResult(
                   question="q", answer="answer", citations=[],
                   knowledge_gap=False, suggested_searches=[],
               ))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/query", params={"q": "test question"})
    assert resp.status_code == 200
    data = resp.json()
    assert "knowledge_gap" in data
    assert "suggested_searches" in data


def test_query_response_gap_true_includes_suggestions(tmp_wiki):
    """When knowledge_gap=True, suggested_searches must be a non-empty list."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.agents.query_agent import QueryResult
    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(return_value=QueryResult(
                   question="q", answer="No info found.", citations=[],
                   knowledge_gap=True,
                   suggested_searches=["canadian vegetable spring planting", "frost dates Canada"],
               ))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/query", params={"q": "vegetables in Canada?"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["knowledge_gap"] is True
    assert data["suggested_searches"] == ["canadian vegetable spring planting", "frost dates Canada"]


def test_query_post_response_includes_gap_fields(tmp_wiki):
    """POST /query must also include knowledge_gap and suggested_searches."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.agents.query_agent import QueryResult
    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(return_value=QueryResult(
                   question="q", answer="answer", citations=[],
                   knowledge_gap=True, suggested_searches=["search string"],
               ))):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/query", json={"question": "test"})
    assert resp.status_code == 200
    data = resp.json()
    assert "knowledge_gap" in data
    assert "suggested_searches" in data


def test_job_response_includes_progress_field(tmp_wiki):
    """GET /jobs/{id} must include a progress field (may be null)."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import Job, JobStatus
    fake_job = Job(id="job-p1", operation="ingest", payload={"source": "search for: housing"},
                   status=JobStatus.PENDING, retries=0, error=None, progress=None)
    with patch("synthadoc.core.queue.JobQueue.get_job",
               new=AsyncMock(return_value=fake_job)):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/jobs/job-p1")
    assert resp.status_code == 200
    assert "progress" in resp.json()


def test_list_jobs_includes_progress_field(tmp_wiki):
    """GET /jobs must include progress field on each job."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import Job, JobStatus
    fake_job = Job(id="job-p2", operation="ingest", payload={"source": "file.pdf"},
                   status=JobStatus.PENDING, retries=0, error=None, progress=None)
    with patch("synthadoc.core.queue.JobQueue.list_jobs",
               new=AsyncMock(return_value=[fake_job])):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/jobs")
    assert resp.status_code == 200
    jobs = resp.json()
    assert len(jobs) >= 1
    for job in jobs:
        assert "progress" in job


def test_list_jobs_sort_params_forwarded_to_queue(tmp_wiki):
    """GET /jobs?sort=operation&order=desc must pass sort_by and order to queue.list_jobs."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import Job, JobStatus
    fake_job = Job(id="job-s1", operation="lint", payload={},
                   status=JobStatus.PENDING, retries=0, error=None)
    captured = {}

    async def mock_list_jobs(self, status=None, sort_by="created_at", order="asc"):
        captured["sort_by"] = sort_by
        captured["order"] = order
        return [fake_job]

    with patch("synthadoc.core.queue.JobQueue.list_jobs", new=mock_list_jobs):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.get("/jobs?sort=operation&order=desc")
    assert resp.status_code == 200
    assert captured["sort_by"] == "operation"
    assert captured["order"] == "desc"


def test_analyse_endpoint_returns_structure(tmp_wiki):
    """POST /analyse returns source and analysis keys."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.skills.base import ExtractedContent

    app = create_app(wiki_root=tmp_wiki)
    mock_extracted = ExtractedContent(text="AI is important.", source_path="test.md", metadata={}) # type: ignore
    mock_analysis = {"entities": ["AI"], "tags": ["ai"], "summary": "AI summary.", "relevant": True}

    with patch("synthadoc.agents.skill_agent.SkillAgent.extract",
               new=AsyncMock(return_value=mock_extracted)), \
         patch("synthadoc.agents.ingest_agent.IngestAgent._analyse",
               new=AsyncMock(return_value=mock_analysis)), \
         patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": "test.md"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "test.md"
    assert "analysis" in data
    assert "entities" in data["analysis"]


def test_analyse_endpoint_empty_wiki(tmp_wiki):
    """POST /analyse works when the wiki has no pages."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.skills.base import ExtractedContent

    app = create_app(wiki_root=tmp_wiki)
    mock_extracted = ExtractedContent(text="", source_path="empty.md", metadata={})
    mock_analysis = {"entities": [], "tags": [], "summary": "", "relevant": False}

    with patch("synthadoc.agents.skill_agent.SkillAgent.extract",
               new=AsyncMock(return_value=mock_extracted)), \
         patch("synthadoc.agents.ingest_agent.IngestAgent._analyse",
               new=AsyncMock(return_value=mock_analysis)), \
         patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": "empty.md"})

    assert resp.status_code == 200
    assert resp.json()["source"] == "empty.md"


def test_analyse_endpoint_rejects_path_outside_wiki_root(tmp_wiki):
    """POST /analyse with an absolute source path outside wiki_root is rejected with 403."""
    from synthadoc.integration.http_server import create_app

    app = create_app(wiki_root=tmp_wiki)
    outside = tmp_wiki.parent / "outside" / "file.md"
    outside.parent.mkdir()
    outside.write_text("# Bad")

    with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": str(outside)})

    assert resp.status_code == 403


def test_analyse_endpoint_allows_outside_path_when_server_opts_in(tmp_wiki):
    """With the server-side allow_external_paths opt-in, /analyse accepts the same
    outside-root files that `ingest` accepts (CLI `ingest <file> --analyse-only`)."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.skills.base import ExtractedContent

    (tmp_wiki / ".synthadoc" / "config.toml").write_text(
        "[server]\nallow_external_paths = true\n", encoding="utf-8")
    app = create_app(wiki_root=tmp_wiki)
    outside = tmp_wiki.parent / "outside2" / "file.md"
    outside.parent.mkdir()
    outside.write_text("# Ok")
    extracted = ExtractedContent(text="ok", source_path=str(outside), metadata={})  # type: ignore

    with patch("synthadoc.agents.skill_agent.SkillAgent.extract",
               new=AsyncMock(return_value=extracted)),          patch("synthadoc.agents.ingest_agent.IngestAgent._analyse",
               new=AsyncMock(return_value={"entities": [], "tags": [], "summary": "s", "relevant": True})),          patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": str(outside)})

    assert resp.status_code == 200


def test_analyse_endpoint_ignores_client_supplied_allow_flag(tmp_wiki, monkeypatch):
    """A request body cannot enable external paths; only server config can."""
    from synthadoc.integration.http_server import create_app

    monkeypatch.delenv("SYNTHADOC_ALLOW_EXTERNAL_PATHS", raising=False)
    app = create_app(wiki_root=tmp_wiki)
    outside = tmp_wiki.parent / "outside3" / "file.md"
    outside.parent.mkdir()
    outside.write_text("# Bad")

    with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse",
                               json={"source": str(outside), "allow_external_paths": True})

    assert resp.status_code == 403


def test_enqueue_lint_adversarial_param_forwarded(tmp_wiki):
    """POST /jobs/lint with adversarial: false enqueues payload with adversarial=False."""
    from synthadoc.integration.http_server import create_app
    from unittest.mock import AsyncMock, patch
    app = create_app(wiki_root=tmp_wiki)
    enqueued = {}

    async def capture_enqueue(op, payload, *, submitter=None):
        enqueued.update(payload)
        return "job-xyz"

    with patch("synthadoc.core.queue.JobQueue.enqueue", side_effect=capture_enqueue):
        with TestClient(app) as client:
            resp = client.post("/jobs/lint", json={"adversarial": False})
    assert resp.status_code == 200
    assert enqueued.get("adversarial") is False


def test_provenance_citations_empty(tmp_wiki):
    """GET /provenance/citations returns empty list when no citations."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/provenance/citations")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 0
    assert data["citations"] == []


def test_provenance_citations_returns_data(tmp_wiki):
    """GET /provenance/citations returns recorded citations."""
    from synthadoc.integration.http_server import create_app
    # Seed the DB used by the test server
    db_path = tmp_wiki / ".synthadoc" / "audit.db"
    db = AuditDB(db_path)
    asyncio.run(db.init())
    asyncio.run(db.record_claim_citations("alan-turing", [
        {"source_file": "bio.txt", "line_start": 1, "line_end": 10,
         "claim_excerpt": "Turing proposed the test"}
    ]))
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/provenance/citations")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["citations"][0]["page_slug"] == "alan-turing"


def test_provenance_citations_filter_by_page(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/provenance/citations?page=alan-turing")
    assert resp.status_code == 200
    data = resp.json()
    assert "total" in data
    assert "citations" in data


def test_provenance_citations_pagination(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/provenance/citations?limit=10&offset=0")
    assert resp.status_code == 200
    data = resp.json()
    assert "total" in data
    assert "citations" in data


def test_provenance_citations_broken_returns_correct_total(tmp_wiki):
    """GET /provenance/citations?broken=true must return the full total, not just page size."""
    from synthadoc.integration.http_server import create_app
    db_path = tmp_wiki / ".synthadoc" / "audit.db"
    db = AuditDB(db_path)
    asyncio.run(db.init())
    asyncio.run(db.write_event(
        event="citation_validation_failed",
        metadata={"slug": "p", "citation": "^[x:1-2]", "reason": "broken_ref"},
    ))
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/provenance/citations?broken=true")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] >= 1
    assert len(data["citations"]) >= 1


def test_lint_report_includes_adversarial_warnings(tmp_wiki):
    """GET /lint/report returns adversarial_warnings from page lint_warnings frontmatter."""
    wiki_dir = tmp_wiki / "wiki"
    wiki_dir.mkdir(exist_ok=True)
    # Real ingest always stores absolute paths; relative paths are placeholder entries
    # that _is_reingestable() filters out.  Use an absolute path to test the positive case.
    abs_source = str(tmp_wiki / "raw_sources" / "study.pdf")
    (wiki_dir / "flagged-page.md").write_text(
        "---\n"
        "status: active\n"
        "sources:\n"
        f"  - {{file: '{abs_source}', hash: 'abc', size: 1000, ingested: '2026-05-01'}}\n"
        "lint_warnings:\n"
        "  - claim: 'Claim A'\n"
        "    concern: 'Overstated'\n"
        "---\n\n# Flagged Page\n",
        encoding="utf-8",
    )
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        r = client.get("/lint/report")
    assert r.status_code == 200
    data = r.json()
    assert "adversarial_warnings" in data
    assert len(data["adversarial_warnings"]) == 1
    entry = data["adversarial_warnings"][0]
    assert entry["slug"] == "flagged-page"
    assert entry["warnings"][0]["claim"] == "Claim A"
    assert len(entry["suggested_reingests"]) == 1
    assert "study.pdf" in entry["suggested_reingests"][0]


def test_lint_report_masks_source_urls(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    (tmp_wiki / "wiki" / "secret-source.md").write_text(
        "---\n"
        "status: active\n"
        "sources:\n"
        "  - file: 'https://example.com/v?token=CANARY'\n"
        "    hash: abc\n"
        "    size: 45000\n"
        "    ingested: '2026-07-12'\n"
        "    truncated: true\n"
        "lint_warnings:\n"
        "  - claim: 'Claim A'\n"
        "    concern: 'Overstated'\n"
        "---\n\n# Secret Source\n",
        encoding="utf-8")
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lint/report")
    assert "CANARY" not in resp.text
    data = resp.json()
    assert data["truncated_sources"][0]["file"] == "https://example.com/v?token=[REDACTED]"
    assert "?token=[REDACTED]" in data["truncated_sources"][0]["suggested_reingest"]
    assert "?token=[REDACTED]" in data["adversarial_warnings"][0]["suggested_reingests"][0]


def test_provenance_masks_source_file(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    url = "https://example.com/v?api_key=CANARY"

    async def seed():
        db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
        await db.init()
        await db.record_claim_citations("p", [{
            "source_file": url, "line_start": 1, "line_end": 2, "claim_excerpt": "x"}])
        await db.record_audit_event("j1", "citation_validation_failed", {
            "page_slug": "p", "source_file": url, "citation": "[[c]]", "reason": "r"})

    asyncio.run(seed())
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        normal = client.get("/provenance/citations")
        broken = client.get("/provenance/citations?broken=true")
    for resp in (normal, broken):
        assert "CANARY" not in resp.text
        assert resp.json()["citations"][0]["source_file"] == "https://example.com/v?api_key=[REDACTED]"


def test_lifecycle_pages_endpoint_returns_list(tmp_wiki):
    """GET /lifecycle/pages returns current state per slug from page_states table."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/pages")
    assert resp.status_code == 200
    data = resp.json()
    assert "pages" in data
    assert isinstance(data["pages"], list)


def test_lifecycle_status_endpoint(tmp_wiki):
    """GET /lifecycle/status returns flat counts for all 5 lifecycle states."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/status")
    assert resp.status_code == 200
    data = resp.json()
    for state in ("draft", "active", "contradicted", "stale", "archived"):
        assert state in data, f"Missing state '{state}' in /lifecycle/status response"
    assert "counts" not in data


def test_lifecycle_status_includes_unlinted_for_new_pages(tmp_wiki):
    """GET /lifecycle/status includes 'unlinted' count when pages exist with no state."""
    from synthadoc.integration.http_server import create_app
    # Write a page that has no page_states entry (never linted)
    (tmp_wiki / "wiki" / "brand-new.md").write_text("# Brand New\nstatus: active\n", encoding="utf-8")
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/status")
    assert resp.status_code == 200
    data = resp.json()
    # The new page has no audit DB entry → should appear in unlinted
    assert data.get("unlinted", 0) >= 1


def test_lifecycle_status_reports_broken_wikilinks(tmp_wiki):
    """GET /lifecycle/status includes 'broken_wikilinks' when active pages have dead links."""
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage, WikiPage
    # Write an active page with a dead [[wikilink]]
    page = WikiPage(title="Page A", tags=[], content="See [[nonexistent-page]] for details.",
                    status="active", confidence="high", sources=[])
    WikiStorage(tmp_wiki / "wiki").write_page("page-a", page)
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("page-a", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("broken_wikilinks", 0) >= 1, (
        "Expected broken_wikilinks >= 1 in /lifecycle/status when a page has a dead link"
    )


def test_lifecycle_status_no_broken_wikilinks_when_links_valid(tmp_wiki):
    """GET /lifecycle/status omits 'broken_wikilinks' when all [[links]] resolve."""
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage, WikiPage
    store = WikiStorage(tmp_wiki / "wiki")
    for slug, content in (("page-b", "See [[page-c]] for details."), ("page-c", "Content.")):
        store.write_page(slug, WikiPage(title=slug, tags=[], content=content,
                                        status="active", confidence="high", sources=[]))
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    for slug in ("page-b", "page-c"):
        asyncio.run(db.set_page_state(slug, "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("broken_wikilinks", 0) == 0, (
        "Expected no broken_wikilinks when all [[links]] resolve to existing pages"
    )


def test_lifecycle_events_endpoint(tmp_wiki):
    """GET /lifecycle/events returns paginated events."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/events?limit=5&offset=0")
    assert resp.status_code == 200
    data = resp.json()
    assert "events" in data
    assert "total" in data


def test_lifecycle_events_total_uses_db_count_not_filtered_len(tmp_wiki):
    """BUG-20: total must reflect the DB row count, not len(filtered_page).

    Seed one scaffold event (overview) and one real event. Request with limit=1
    so overview falls on page 0. After filtering, len(events)==0, but total must
    still equal the DB count (2), not 0.
    """
    import asyncio
    from synthadoc.integration.http_server import create_app

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.record_lifecycle_event("overview", "draft", "active", "mcp", "test"))
    asyncio.run(db.record_lifecycle_event("real-page", "draft", "active", "mcp", "test"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lifecycle/events?limit=1&offset=0")

    assert resp.status_code == 200
    data = resp.json()
    # The filtered page may have 0 or 1 visible events, but total must be 2
    assert data["total"] == 2


def test_lifecycle_transition_valid(tmp_wiki):
    """POST /lifecycle/transition moves a draft page to active and returns slug/states/timestamp."""
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage, WikiPage

    wiki_dir = tmp_wiki / "wiki"
    page = WikiPage(title="Test", tags=[], content="# Test",
                    status="draft", confidence="medium", sources=[])
    WikiStorage(wiki_dir).write_page("test-page", page)

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("test-page", "draft", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "test-page", "to_state": "active", "reason": "reviewed"
        })
    assert resp.status_code == 200
    data = resp.json()
    assert data["slug"] == "test-page"
    assert data["from_state"] == "draft"
    assert data["to_state"] == "active"
    assert "timestamp" in data
    assert "ok" not in data


def test_lifecycle_transition_page_not_found(tmp_wiki):
    """POST /lifecycle/transition returns 404 when page is missing."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "no-such-page", "to_state": "active", "reason": "test"
        })
    assert resp.status_code == 404


def test_staging_policy_get(tmp_wiki):
    """GET /staging/policy returns the current policy (defaults to off)."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/staging/policy")
    assert resp.status_code == 200
    data = resp.json()
    assert "policy" in data
    assert "confidence_min" in data


def test_lifecycle_transition_same_state_rejected(tmp_wiki):
    """POST /lifecycle/transition returns 422 when to_state equals current state."""
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage, WikiPage

    wiki_dir = tmp_wiki / "wiki"
    page = WikiPage(title="Test", tags=[], content="# Test",
                    status="active", confidence="medium", sources=[])
    WikiStorage(wiki_dir).write_page("active-page", page)

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("active-page", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "active-page", "to_state": "active", "reason": "test"
        })
    assert resp.status_code == 422
    assert "already in state" in resp.json()["detail"]


def test_lifecycle_transition_any_state_allowed(tmp_wiki):
    """POST /lifecycle/transition permits any cross-state transition (no graph enforcement)."""
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage, WikiPage

    wiki_dir = tmp_wiki / "wiki"
    for slug, status in [("page-a", "stale"), ("page-b", "contradicted")]:
        page = WikiPage(title=slug, tags=[], content=f"# {slug}",
                        status=status, confidence="medium", sources=[])
        WikiStorage(wiki_dir).write_page(slug, page)

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("page-a", "stale", "lint"))
    asyncio.run(db.set_page_state("page-b", "contradicted", "lint"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        # stale → active (previously blocked)
        r1 = client.post("/lifecycle/transition", json={
            "slug": "page-a", "to_state": "active", "reason": "manual review"
        })
        # contradicted → active (previously blocked)
        r2 = client.post("/lifecycle/transition", json={
            "slug": "page-b", "to_state": "active", "reason": "contradiction resolved"
        })
    assert r1.status_code == 200, r1.json()
    assert r2.status_code == 200, r2.json()


def test_lifecycle_transition_to_contradicted_clears_stale_last_fix_record(tmp_wiki):
    """A manual active/stale -> contradicted transition must clear a stale
    last_fix_record, the same way the adversarial gate's automated demotion
    already does in lint_agent.py.

    Without this, a page fixed once (last_fix_record stays set by design
    after promotion, so a later rollback can reach it) and later manually
    re-flagged as contradicted via this endpoint would carry that stale
    record into the new resolution episode. A retry inside
    tool_propose_and_apply would then chain onto it, and "roll back" would
    silently restore content from the OLD, already-resolved episode instead
    of the page as it stood just before this new contradiction.
    """
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage, WikiPage

    wiki_dir = tmp_wiki / "wiki"
    page = WikiPage(
        title="Suspect", tags=[], content="# Suspect",
        status="active", confidence="medium", sources=[],
        last_fix_record={
            "slug": "suspect", "snapshot_id": 1, "snapshot_index_before": 1,
            "timestamp": "2026-01-01T00:00:00+00:00", "strategy_name": "Strategy 1",
            "pre_fix_status": "contradicted", "pre_fix_contradiction_note": None,
        },
    )
    WikiStorage(wiki_dir).write_page("suspect", page)

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("suspect", "active", "lint"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "suspect", "to_state": "contradicted", "reason": "manual re-flag"
        })
    assert resp.status_code == 200, resp.json()

    reread = WikiStorage(wiki_dir).read_page("suspect")
    assert reread is not None
    assert reread.status == "contradicted"
    assert reread.last_fix_record is None, (
        "Stale last_fix_record from the earlier, already-promoted episode "
        "must be cleared on a fresh manual demotion to contradicted."
    )


def test_audit_events_endpoint(tmp_wiki):
    """GET /audit/events returns records."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/audit/events?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    assert "records" in data
    assert "total" in data


def test_cancel_pending_jobs_endpoint(tmp_wiki):
    """POST /jobs/cancel-pending cancels all pending jobs."""
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.cancel_pending",
               new=AsyncMock(return_value=0)):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post("/jobs/cancel-pending")
    assert resp.status_code == 200
    assert resp.json()["cancelled"] == 0


def test_delete_job_endpoint_not_found(tmp_wiki):
    """DELETE /jobs/{id} returns 404 when job does not exist."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import Job, JobStatus
    with patch("synthadoc.core.queue.JobQueue.list_jobs",
               new=AsyncMock(return_value=[])):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.delete("/jobs/no-such-job")
    assert resp.status_code == 404


def test_delete_completed_job_endpoint(tmp_wiki):
    """DELETE /jobs/{id} removes a completed job."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import Job, JobStatus
    import datetime
    completed_job = Job(id="done-1", operation="lint", payload={},
                        status=JobStatus.COMPLETED, retries=0, error=None,
                        created_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    with patch("synthadoc.core.queue.JobQueue.get_job",
               new=AsyncMock(return_value=completed_job)):
        with patch("synthadoc.core.queue.JobQueue.delete", new=AsyncMock()):
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.delete("/jobs/done-1")
    assert resp.status_code == 200
    assert resp.json()["deleted"] == "done-1"


def test_delete_pending_job_returns_409(tmp_wiki):
    """DELETE /jobs/{id} returns 409 when the job is still pending."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.core.queue import Job, JobStatus
    import datetime
    pending_job = Job(id="run-1", operation="lint", payload={},
                      status=JobStatus.PENDING, retries=0, error=None,
                      created_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    with patch("synthadoc.core.queue.JobQueue.get_job",
               new=AsyncMock(return_value=pending_job)):
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.delete("/jobs/run-1")
    assert resp.status_code == 409


def test_parse_retry_after_with_match():
    """_parse_retry_after extracts seconds from rate-limit error messages."""
    from synthadoc.integration.http_server import _parse_retry_after
    exc = Exception("Please try again in 1m 30.5s.")
    assert _parse_retry_after(exc) == pytest.approx(90.5)


def test_parse_retry_after_no_match_returns_default():
    """_parse_retry_after returns default when message does not match."""
    from synthadoc.integration.http_server import _parse_retry_after
    assert _parse_retry_after(Exception("unrelated error")) == 60.0


def test_config_endpoint_returns_lint_settings(tmp_wiki):
    """GET /config exposes check_url_availability from the server config."""
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/config")
    assert resp.status_code == 200
    data = resp.json()
    assert "check_url_availability" in data
    assert isinstance(data["check_url_availability"], bool)


def test_query_endpoint_returns_cached_result(tmp_wiki):
    """GET /query must return a cached answer on second identical call."""
    from synthadoc.integration.http_server import create_app
    from fastapi.testclient import TestClient
    from unittest.mock import AsyncMock, patch
    from synthadoc.agents.query_agent import QueryResult

    app = create_app(wiki_root=tmp_wiki)
    mock_result = QueryResult(
        question="what is AI",
        answer="test answer",
        citations=[],
        knowledge_gap=False,
        suggested_searches=[],
    )

    with patch("synthadoc.core.orchestrator.Orchestrator.query",
               new=AsyncMock(return_value=mock_result)) as mock_query:
        with TestClient(app) as client:
            resp1 = client.get("/query?q=what+is+AI")
            resp2 = client.get("/query?q=what+is+AI")

    assert resp1.status_code == 200
    assert resp2.status_code == 200
    assert resp1.json()["answer"] == "test answer"
    assert resp2.json()["answer"] == "test answer"
    # Second call should hit cache — LLM called only once
    assert mock_query.call_count == 1


def test_lifecycle_transition_bumps_epoch(tmp_wiki):
    """A lifecycle transition must increment the orchestrator's wiki_epoch."""
    from synthadoc.integration.http_server import create_app
    from fastapi.testclient import TestClient

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "test-page.md").write_text(
        "---\nstatus: draft\n---\n# Test Page\n",
        encoding="utf-8",
    )
    app = create_app(wiki_root=tmp_wiki)
    with TestClient(app) as client:
        epoch_before = client.app.state.orch._wiki_epoch # type: ignore
        resp = client.post("/lifecycle/transition",
                           json={"slug": "test-page", "to_state": "active", "reason": "test"})
        epoch_after = client.app.state.orch._wiki_epoch # type: ignore
    if resp.status_code == 200:
        assert epoch_after > epoch_before


# ---------------------------------------------------------------------------
# Citation issues — HTTP API lint report (regression: endpoint never called
# _check_page_citations, so citation_issues was always absent)
# ---------------------------------------------------------------------------

def test_lint_report_returns_citation_issues_keys(tmp_wiki):
    """GET /lint/report must always include citation_issues and citation_issues_by_slug keys.

    Regression: the HTTP endpoint skipped _check_page_citations entirely, so
    the two citation keys were absent even though CLI showed 205 issues.
    """
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lint/report")
    assert resp.status_code == 200
    data = resp.json()
    assert "citation_issues" in data
    assert "citation_issues_by_slug" in data


def test_lint_report_includes_citation_issues_for_broken_refs(tmp_wiki):
    """A page body with ^[FILENAME:3-5] and source named 'real-source.txt' must
    appear in citation_issues as a broken_ref.

    The citation uses 'FILENAME' as the source name, but the source's actual
    basename is 'real-source.txt', so the reference is broken.
    """
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "cited-page.md").write_text(
        "---\n"
        "status: active\n"
        "sources:\n"
        "  - file: '/docs/real-source.txt'\n"
        "    hash: deadbeef\n"
        "    size: 1000\n"
        "    ingested: '2026-07-12'\n"
        "---\n\n"
        "# Cited Page\n\n"
        "Some content. ^[FILENAME:3-5]\n",
        encoding="utf-8",
    )

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lint/report")
    assert resp.status_code == 200
    data = resp.json()
    issues = data.get("citation_issues", [])
    # At least one broken_ref for cited-page
    assert any(i["slug"] == "cited-page" and i["reason"] == "broken_ref" for i in issues), \
        f"No broken_ref for cited-page in: {issues}"


def test_lifecycle_transition_archive_cascades_wikilinks(tmp_wiki):
    """POST /lifecycle/transition to archived triggers cascade_archive.

    A referencing page that contains [[archived-page]] must have that wikilink
    removed, and the response must list the referencing slug in
    cascade_links_removed_from.
    """
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage

    wiki_dir = tmp_wiki / "wiki"

    # Page to archive
    (wiki_dir / "archived-page.md").write_text(
        "---\nstatus: active\n---\n# Archived Page\n\nSome content.\n",
        encoding="utf-8",
    )
    # Page that references the page to be archived
    (wiki_dir / "referencing-page.md").write_text(
        "---\nstatus: active\n---\n# Referencing Page\n\nSee also [[archived-page]] for details.\n",
        encoding="utf-8",
    )

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("archived-page", "active", "ingest"))
    asyncio.run(db.set_page_state("referencing-page", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "archived-page",
            "to_state": "archived",
            "reason": "no longer relevant",
        })

    assert resp.status_code == 200
    data = resp.json()
    assert "cascade_links_removed_from" in data
    assert "referencing-page" in data["cascade_links_removed_from"]

    # The referencing page's content must no longer contain the dead wikilink
    store = WikiStorage(wiki_dir)
    updated = store.read_page("referencing-page")
    assert updated is not None
    assert "[[archived-page]]" not in updated.content


def test_lifecycle_transition_non_archive_has_empty_cascade(tmp_wiki):
    """POST /lifecycle/transition to a non-archived state always returns
    cascade_links_removed_from as an empty list.
    """
    import asyncio
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "draft-page.md").write_text(
        "---\nstatus: draft\n---\n# Draft\n",
        encoding="utf-8",
    )

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("draft-page", "draft", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "draft-page",
            "to_state": "active",
            "reason": "reviewed",
        })

    assert resp.status_code == 200
    data = resp.json()
    assert "cascade_links_removed_from" in data
    assert data["cascade_links_removed_from"] == []


def test_lifecycle_transition_archive_with_superseded_by_succeeds(tmp_wiki):
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "old-cpu.md").write_text(
        "---\nstatus: active\n---\n# Old CPU\n\nRetired.\n", encoding="utf-8")
    (wiki_dir / "new-cpu.md").write_text(
        "---\nstatus: active\n---\n# New CPU\n\nCurrent.\n", encoding="utf-8")
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("old-cpu", "active", "ingest"))
    asyncio.run(db.set_page_state("new-cpu", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "old-cpu", "to_state": "archived", "reason": "replaced",
            "superseded_by": "new-cpu",
        })
    assert resp.status_code == 200, resp.json()

    store = WikiStorage(wiki_dir)
    assert store.read_page("old-cpu").superseded_by == "new-cpu"


def test_lifecycle_transition_restore_clears_stale_superseded_by(tmp_wiki):
    """Restoring an archived page must clear superseded_by — otherwise a later,
    unrelated archive with no replacement would still carry the old one."""
    import asyncio
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.wiki import WikiStorage

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "old-cpu.md").write_text(
        "---\nstatus: active\n---\n# Old CPU\n\nRetired.\n", encoding="utf-8")
    (wiki_dir / "new-cpu.md").write_text(
        "---\nstatus: active\n---\n# New CPU\n\nCurrent.\n", encoding="utf-8")
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("old-cpu", "active", "ingest"))
    asyncio.run(db.set_page_state("new-cpu", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "old-cpu", "to_state": "archived", "reason": "replaced",
            "superseded_by": "new-cpu",
        })
        assert resp.status_code == 200, resp.json()

        # Restore: archived → draft. Must clear the stale superseded_by.
        resp = client.post("/lifecycle/transition", json={
            "slug": "old-cpu", "to_state": "draft", "reason": "re-opening",
        })
        assert resp.status_code == 200, resp.json()

    store = WikiStorage(wiki_dir)
    assert store.read_page("old-cpu").superseded_by is None


def test_lifecycle_transition_superseded_by_rejected_on_non_archive(tmp_wiki):
    import asyncio
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "a.md").write_text("---\nstatus: draft\n---\n# A\n\nBody.\n", encoding="utf-8")
    (wiki_dir / "b.md").write_text("---\nstatus: active\n---\n# B\n\nBody.\n", encoding="utf-8")
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("a", "draft", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "a", "to_state": "active", "reason": "reviewed",
            "superseded_by": "b",
        })
    assert resp.status_code == 422
    assert "superseded_by" in resp.json()["detail"]


def test_lifecycle_transition_superseded_by_rejects_self_reference(tmp_wiki):
    import asyncio
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "a.md").write_text("---\nstatus: active\n---\n# A\n\nBody.\n", encoding="utf-8")
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("a", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "a", "to_state": "archived", "reason": "retired",
            "superseded_by": "a",
        })
    assert resp.status_code == 422
    assert "itself" in resp.json()["detail"]


def test_lifecycle_transition_superseded_by_404_when_target_missing(tmp_wiki):
    import asyncio
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "a.md").write_text("---\nstatus: active\n---\n# A\n\nBody.\n", encoding="utf-8")
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("a", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "a", "to_state": "archived", "reason": "retired",
            "superseded_by": "does-not-exist",
        })
    assert resp.status_code == 404


def test_lifecycle_transition_superseded_by_path_shaped_returns_clean_4xx_not_500(tmp_wiki):
    """A path-shaped superseded_by (e.g. 'x/y' or '../a') can never name a real page —
    it must return a clean 4xx, not crash with an unhandled PermissionError (500)."""
    import asyncio
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "a.md").write_text("---\nstatus: active\n---\n# A\n\nBody.\n", encoding="utf-8")
    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("a", "active", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        for bad_slug in ("x/y", "../a"):
            resp = client.post("/lifecycle/transition", json={
                "slug": "a", "to_state": "archived", "reason": "retired",
                "superseded_by": bad_slug,
            })
            assert resp.status_code < 500, (bad_slug, resp.status_code, resp.text)


def test_lifecycle_transition_returns_slug_states_timestamp(tmp_wiki):
    """POST /lifecycle/transition always returns slug, from_state, to_state, timestamp."""
    import asyncio
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "my-page.md").write_text(
        "---\nstatus: draft\n---\n# My Page\n",
        encoding="utf-8",
    )

    db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.set_page_state("my-page", "draft", "ingest"))

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/lifecycle/transition", json={
            "slug": "my-page",
            "to_state": "active",
            "reason": "reviewed",
        })

    assert resp.status_code == 200
    data = resp.json()
    assert data["slug"] == "my-page"
    assert data["from_state"] == "draft"
    assert data["to_state"] == "active"
    assert "timestamp" in data
    assert "cascade_links_removed_from" in data


def test_lint_report_returns_truncated_sources(tmp_wiki):
    """A page with truncated: true in a source must appear in truncated_sources.

    Regression: while the CLI showed truncated sources and the plugin showed them,
    the HTTP API's /lint/report endpoint also needs to expose them.
    """
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "big-article.md").write_text(
        "---\n"
        "status: active\n"
        "sources:\n"
        "  - file: 'https://example.com/big-article'\n"
        "    hash: abc123\n"
        "    size: 45000\n"
        "    ingested: '2026-07-12'\n"
        "    truncated: true\n"
        "---\n\n"
        "# Big Article\n\n"
        "Some content.\n",
        encoding="utf-8",
    )

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.get("/lint/report")
    assert resp.status_code == 200
    data = resp.json()
    truncated = data.get("truncated_sources", [])
    assert any(e["slug"] == "big-article" for e in truncated), \
        f"big-article not in truncated_sources: {truncated}"


# ------------------------------------------------------------------
# BUG-18 — _graph_task reference retention and deduplication
# ------------------------------------------------------------------

def test_get_graph_stores_task_reference(tmp_wiki):
    """GET /graph must store the background task in _graph_task.

    asyncio.create_task() returns a weak reference — if the caller discards
    the return value the GC can cancel the task mid-execution.  After the
    first /graph request that triggers lazy hydration, _graph_task must be
    non-None.
    """
    import synthadoc.integration.http_server as hs
    from synthadoc.integration.http_server import create_app

    saved = hs._graph_task
    try:
        hs._graph_task = None
        with patch.object(AuditDB, "read_graph", new=AsyncMock(return_value=None)):
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.get("/graph")
        assert resp.status_code == 200
        assert resp.json()["status"] == "computing"
        assert hs._graph_task is not None, "_graph_task must be retained to prevent GC cancellation"
    finally:
        hs._graph_task = saved


def test_get_graph_no_duplicate_task_while_running(tmp_wiki):
    """GET /graph must not spawn a second background task when one is already in flight."""
    import synthadoc.integration.http_server as hs
    from synthadoc.integration.http_server import create_app

    running_task = MagicMock()
    running_task.done.return_value = False

    saved = hs._graph_task
    try:
        hs._graph_task = running_task
        with patch.object(AuditDB, "read_graph", new=AsyncMock(return_value=None)):
            with TestClient(create_app(wiki_root=tmp_wiki)) as client:
                resp = client.get("/graph")
        assert resp.status_code == 200
        assert resp.json()["status"] == "computing"
        assert hs._graph_task is running_task, "_graph_task must not be replaced while the existing task is still running"
    finally:
        hs._graph_task = saved


def test_delete_history_prunes_graph_node(tmp_wiki):
    """DELETE /pages/{slug}/history must remove the slug from the graph cache.

    Live test teardown calls this endpoint.  Without the graph pruning, the
    node persists in graph_nodes until the next full rebuild — causing stale
    artifact nodes to appear in GET /graph (web UI and Obsidian graph modal).
    """
    from synthadoc.integration.http_server import create_app
    from synthadoc.storage.log import AuditDB

    app = create_app(wiki_root=tmp_wiki)

    async def _seed_and_check():
        audit = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
        await audit.init()
        # Seed a graph node for a test-artifact slug
        await audit.write_graph(
            [{"slug": "live-lint-snap-test", "cluster_id": 0}],
            [],
        )
        graph_before = await audit.read_graph()
        assert any(n["slug"] == "live-lint-snap-test" for n in graph_before["nodes"]) # type: ignore

    import asyncio
    asyncio.run(_seed_and_check())

    with TestClient(app) as client:
        resp = client.delete("/pages/live-lint-snap-test/history")
    assert resp.status_code == 200

    # Verify the graph node was pruned.  Use plain sqlite3 rather than asyncio.run()
    # to avoid the anyio-portal / event-loop deadlock on Windows CI: after
    # TestClient.__exit__, the anyio blocking-portal thread may still be alive when
    # asyncio.run() starts a second event loop in the main thread, causing a hang.
    # (Same pattern as commit 34bbdef — test_lifecycle_snapshots fix.)
    import sqlite3 as _sqlite3
    db_path = str(tmp_wiki / ".synthadoc" / "audit.db")
    with _sqlite3.connect(db_path) as _conn:
        _rows = _conn.execute(
            "SELECT slug FROM graph_nodes WHERE slug = ?",
            ("live-lint-snap-test",),
        ).fetchall()
    assert not _rows, "graph node must be removed by DELETE /pages/{slug}/history"


# ---------------------------------------------------------------------------
# BUG-21 — _filter_blocked_suggestions domain matching
# ---------------------------------------------------------------------------

def test_filter_blocked_suggestions_removes_www_prefixed_domain():
    """BUG-21: www.example.com in blocked must filter https://www.example.com/…"""
    from synthadoc.integration.http_server import _filter_blocked_suggestions
    blocked = {"www.example.com"}
    suggestions = ["https://www.example.com/article", "some search query"]
    result = _filter_blocked_suggestions(suggestions, blocked)
    assert result == ["some search query"]


def test_filter_blocked_suggestions_www_suggestion_matches_bare_blocked_domain():
    """Suggestion with www. prefix must be filtered when bare domain is blocked."""
    from synthadoc.integration.http_server import _filter_blocked_suggestions
    blocked = {"example.com"}
    suggestions = ["https://www.example.com/article", "safe query"]
    result = _filter_blocked_suggestions(suggestions, blocked)
    assert result == ["safe query"]


def test_filter_blocked_suggestions_does_not_misstrip_www2():
    """www2.example.com must not be mangled; only the literal 'www.' prefix is stripped."""
    from synthadoc.integration.http_server import _filter_blocked_suggestions
    blocked = {"www2.example.com"}
    suggestions = ["https://www2.example.com/page", "https://example.com/other"]
    result = _filter_blocked_suggestions(suggestions, blocked)
    # www2.example.com is in blocked directly, so it is removed
    assert "https://www2.example.com/page" not in result
    # example.com is not blocked
    assert "https://example.com/other" in result


def test_filter_blocked_suggestions_keeps_unblocked_urls():
    """URLs from non-blocked domains pass through unchanged."""
    from synthadoc.integration.http_server import _filter_blocked_suggestions
    blocked = {"blocked.com"}
    suggestions = ["https://safe.com/page", "https://www.blocked.com/x", "query"]
    result = _filter_blocked_suggestions(suggestions, blocked)
    assert "https://safe.com/page" in result
    assert "https://www.blocked.com/x" not in result
    assert "query" in result


def test_ingest_endpoint_ignores_allow_external_paths_in_body(tmp_wiki):
    """Sending allow_external_paths in the POST body must have no effect on the queued payload.

    Before issue #565 the server would honour this flag for 127.0.0.1 clients,
    making it trivially bypassable behind a reverse proxy.  It is now a
    server-side config setting; the request body field is gone entirely.
    """
    from synthadoc.integration.http_server import create_app
    with patch("synthadoc.core.queue.JobQueue.enqueue",
               new=AsyncMock(return_value="job-sec")) as mock_enqueue:
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            resp = client.post(
                "/jobs/ingest",
                json={"source": "paper.pdf", "allow_external_paths": True},
            )
    assert resp.status_code == 200
    queued_payload = mock_enqueue.call_args[0][1]
    assert "allow_external_paths" not in queued_payload


# ---------------------------------------------------------------------------
# /analyse URL fetches go through the SSRF guard (v1.5.4)
# ---------------------------------------------------------------------------

_ANALYSIS = {"entities": [], "tags": [], "summary": "s", "relevant": True}


@pytest.fixture
def _no_registry(monkeypatch):
    monkeypatch.setattr("synthadoc.cli._wiki.read_registry_all", lambda: {})
    monkeypatch.delenv("SYNTHADOC_ALLOW_PRIVATE_URLS", raising=False)


def _analyse(client, source):
    with patch("synthadoc.agents.ingest_agent.IngestAgent._analyse",
               new=AsyncMock(return_value=_ANALYSIS)):
        return client.post("/analyse", json={"source": source})


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:1/", "http://10.0.0.5/admin",
])
def test_analyse_blocks_internal_urls_with_a_generic_403(tmp_wiki, _no_registry, url):
    from synthadoc.integration.http_server import create_app

    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = _analyse(client, url)

    assert resp.status_code == 403
    assert resp.json()["detail"] == "URL is not permitted."
    assert "169.254" not in resp.text and "10.0.0.5" not in resp.text


def test_analyse_allows_a_private_url_when_the_server_opts_in(tmp_wiki, _no_registry):
    import httpx
    import respx
    from synthadoc.integration.http_server import create_app

    (tmp_wiki / ".synthadoc" / "config.toml").write_text(
        "[server]\nallow_private_urls = true\n", encoding="utf-8")
    app = create_app(wiki_root=tmp_wiki)
    with respx.mock:
        route = respx.get("http://127.0.0.1:8321/doc").mock(
            return_value=httpx.Response(200, text="<html><body><p>intranet doc</p></body></html>"))
        with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
            with TestClient(app) as client:
                resp = _analyse(client, "http://127.0.0.1:8321/doc")

    assert resp.status_code == 200 and route.called


def test_analyse_private_url_setting_hot_reloads(tmp_wiki, _no_registry):
    import httpx
    import respx
    from synthadoc.integration.http_server import create_app

    app = create_app(wiki_root=tmp_wiki)
    with respx.mock:
        respx.get("http://127.0.0.1:8322/doc").mock(
            return_value=httpx.Response(200, text="<html><body><p>doc</p></body></html>"))
        with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
            with TestClient(app) as client:
                assert _analyse(client, "http://127.0.0.1:8322/doc").status_code == 403
                (tmp_wiki / ".synthadoc" / "config.toml").write_text(
                    "[server]\nallow_private_urls = true\n", encoding="utf-8")
                assert _analyse(client, "http://127.0.0.1:8322/doc").status_code == 200


def test_analyse_never_reaches_this_servers_own_port_even_when_private_urls_are_allowed(
        tmp_wiki, _no_registry):
    from synthadoc.integration.http_server import create_app

    (tmp_wiki / ".synthadoc" / "config.toml").write_text(
        "[server]\nport = 7099\nallow_private_urls = true\n", encoding="utf-8")
    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = _analyse(client, "http://127.0.0.1:7099/query?q=x")
    assert resp.status_code == 403


def test_analyse_oversized_url_response_is_413(tmp_wiki, _no_registry):
    import httpx
    import respx
    from synthadoc.integration.http_server import create_app

    (tmp_wiki / ".synthadoc" / "config.toml").write_text(
        "[server]\nallow_private_urls = true\n[ingest]\nmax_download_bytes = 1000\n", encoding="utf-8")
    app = create_app(wiki_root=tmp_wiki)
    with respx.mock:
        respx.get("http://127.0.0.1:8323/big").mock(
            return_value=httpx.Response(200, text="x" * 5000))
        with patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
            with TestClient(app) as client:
                resp = _analyse(client, "http://127.0.0.1:8323/big")
    assert resp.status_code == 413


# ---------------------------------------------------------------------------
# API output is redacted even for data stored before redaction existed (v1.5.4)
# ---------------------------------------------------------------------------

def test_job_endpoints_redact_legacy_raw_errors_and_source_tokens(tmp_wiki):
    import sqlite3
    from synthadoc.integration.http_server import create_app

    app = create_app(wiki_root=tmp_wiki)
    with TestClient(app) as client:
        # Enqueue through the live HTTP route rather than a separate asyncio.run() —
        # a bare asyncio.run() here would touch JobQueue's lock from a second event
        # loop while TestClient's own portal loop (running the worker loop) is still
        # using it, which raises "bound to a different event loop".
        enqueue_resp = client.post(
            "/jobs/ingest",
            json={"source": "https://h.example/feed?api_key=SECRET123&page=2"},
        )
        job_id = enqueue_resp.json()["job_id"]
        db = sqlite3.connect(str(tmp_wiki / ".synthadoc" / "jobs.db"))
        db.execute("UPDATE jobs SET status='dead', error=? WHERE id=?",
                   ("boom Authorization: Bearer abcdefgh12345678", job_id))
        db.commit()
        db.close()

        one = client.get(f"/jobs/{job_id}")
        listing = client.get("/jobs")

    for resp in (one, listing):
        assert resp.status_code == 200
        assert "abcdefgh12345678" not in resp.text and "SECRET123" not in resp.text
    assert one.json()["error"].startswith("boom")
    assert "page=2" in one.json()["payload"]["source"]


def test_audit_endpoints_redact_secrets_in_stored_records(tmp_wiki):
    from synthadoc.integration.http_server import create_app

    app = create_app(wiki_root=tmp_wiki)
    with TestClient(app) as client:
        audit = app.state.orch._audit
        asyncio.run(audit.record_ingest(
            "h1", 10, "https://h.example/feed?api_key=SECRET123&page=2", "page-a", 5, 0.01))
        asyncio.run(audit.record_query("why does password=hunter2value fail?", 0, 3, 0.0))
        responses = [client.get("/audit/history"), client.get("/audit/queries"),
                     client.get("/audit/events"), client.get("/audit/costs")]

    for resp in responses:
        assert resp.status_code == 200
        assert "SECRET123" not in resp.text and "hunter2value" not in resp.text
    assert "page=2" in responses[0].text            # the non-secret part survives


def test_lint_report_lists_adversarial_holds_apart_from_contradictions(tmp_wiki):
    """A page the adversarial gate holds must not be reported as a contradiction."""
    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "held-page.md").write_text("---\nstatus: contradicted\ncontradiction_note: 'adversarial gate: 2 warning(s) >= threshold 2'\nlint_warnings:\n  - {claim: A, concern: x}\n  - {claim: B, concern: y}\n---\n# Held", encoding="utf-8")
    (wiki_dir / "legacy-held.md").write_text("---\nstatus: contradicted\nlint_warnings:\n  - {claim: A, concern: x}\n---\n# Legacy held", encoding="utf-8")
    (wiki_dir / "real-conflict.md").write_text("---\nstatus: contradicted\ncontradiction_note: Source B disputes the date.\n---\n# Real", encoding="utf-8")
    from synthadoc.integration.http_server import create_app
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        data = client.get("/lint/report").json()
    assert data["contradictions"] == ["real-conflict"]
    assert sorted(data["held"]) == ["held-page", "legacy-held"]
    by_slug = {d["slug"]: d for d in data["held_details"]}
    assert by_slug["held-page"]["warning_count"] == 2
    assert by_slug["held-page"]["note"].startswith("adversarial gate:")


def test_retract_apply_masks_page_and_invalidates_cache(tmp_wiki):
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "leaky.md").write_text(
        "---\nstatus: active\n---\n# Leaky\n\napi_key: sk-live-aBc123XyZ999000111\n",
        encoding="utf-8")
    cfg_dir = tmp_wiki / ".synthadoc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        "[security]\nsensitive_scan_enabled = true\n", encoding="utf-8")

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        epoch_before = client.app.state.orch._wiki_epoch  # type: ignore
        resp = client.post("/retract/apply", json={"slugs": ["leaky"]})
        epoch_after = client.app.state.orch._wiki_epoch  # type: ignore
    assert resp.status_code == 200, resp.json()
    data = resp.json()
    assert data["pages_masked"] == 1
    assert "sk-live-aBc123XyZ999000111" not in (wiki_dir / "leaky.md").read_text(encoding="utf-8")
    assert epoch_after > epoch_before


def test_retract_apply_masks_frontmatter_only_secret(tmp_wiki):
    """A secret that lives only in the frontmatter (not the body) must be masked
    via the HTTP endpoint too, and unmodeled frontmatter keys must survive."""
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    secret = "sk-live-aBc123XyZ999000111"
    (wiki_dir / "leaky.md").write_text(
        "---\nstatus: active\n"
        f"resource: https://example.com/doc?api_key={secret}\n"
        "my_custom_property: keep me\n"
        "---\n# Leaky\n\nClean body.\n",
        encoding="utf-8")
    cfg_dir = tmp_wiki / ".synthadoc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        "[security]\nsensitive_scan_enabled = true\n", encoding="utf-8")

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/retract/apply", json={"slugs": ["leaky"]})
    assert resp.status_code == 200, resp.json()
    assert resp.json()["pages_masked"] == 1
    text = (wiki_dir / "leaky.md").read_text(encoding="utf-8")
    assert secret not in text
    assert "api_key=[REDACTED]" in text
    assert "my_custom_property: keep me" in text


def test_retract_apply_no_pages_masked_does_not_invalidate(tmp_wiki):
    """When nothing is masked (unknown slug, or a page with no sensitive data),
    the cache must not be invalidated."""
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    (wiki_dir / "clean.md").write_text(
        "---\nstatus: active\n---\n# Clean\n\nNothing sensitive here.\n",
        encoding="utf-8")
    cfg_dir = tmp_wiki / ".synthadoc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        "[security]\nsensitive_scan_enabled = true\n", encoding="utf-8")

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        epoch_before = client.app.state.orch._wiki_epoch  # type: ignore
        resp = client.post("/retract/apply", json={"slugs": ["clean", "does-not-exist"]})
        epoch_after = client.app.state.orch._wiki_epoch  # type: ignore
    assert resp.status_code == 200, resp.json()
    data = resp.json()
    assert data["pages_masked"] == 0
    assert epoch_after == epoch_before


def test_retract_apply_rejects_malformed_slug_before_masking_anything(tmp_wiki):
    """A malformed slug anywhere in the batch must reject the whole request atomically,
    before apply_retract() touches disk for any slug — including earlier, well-formed
    slugs in the same batch. Otherwise a sequential per-slug loop can mask slug 1 to
    disk, then raise on slug 2, aborting before the cache-invalidation check ever runs:
    the live cache would keep serving the stale, pre-mask content for slug 1 even
    though the secret was already stripped from disk.
    """
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    secret = "sk-live-aBc123XyZ999000111"
    (wiki_dir / "leaky.md").write_text(
        f"---\nstatus: active\n---\n# Leaky\n\napi_key: {secret}\n",
        encoding="utf-8")
    cfg_dir = tmp_wiki / ".synthadoc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        "[security]\nsensitive_scan_enabled = true\n", encoding="utf-8")

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/retract/apply", json={"slugs": ["leaky", "a/b"]})
    assert resp.status_code == 404, resp.json()
    assert secret in (wiki_dir / "leaky.md").read_text(encoding="utf-8")


def test_retract_apply_requires_operate_scope(tmp_wiki):
    """Confirm the route is registered in ROUTE_SCOPES — a request with no matching
    scope must be refused, not silently allowed through an unlisted-route gap."""
    from synthadoc.auth.scope_map import ROUTE_SCOPES
    assert ROUTE_SCOPES.get(("POST", "/retract/apply")) == "operate"


# ---------------------------------------------------------------------------
# Startup: the one-time retract backfill (Task 7)
# ---------------------------------------------------------------------------

_BACKFILL_SECRET = "sk-live-aBc123XyZ999000111"


def test_server_startup_runs_retract_backfill_once(tmp_wiki):
    """A wiki with a page retracted under the pre-this-fix code (a `retract_scan`
    audit event, but a historical snapshot that still holds the raw value) gets
    that snapshot masked shortly after server startup, and the marker recorded —
    with no manual `synthadoc retract backfill` needed."""
    import time
    from synthadoc.integration.http_server import create_app

    audit_db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")

    async def _seed():
        await audit_db.init()
        await audit_db.record_lifecycle_event(
            "leaky", "draft", "active", "reviewed", "user",
            content_snapshot=f"api_key: {_BACKFILL_SECRET}", force=True,
        )
        await audit_db.record_retract_event(
            slug="leaky", matches_count=1, pattern_names=["api_key"], applied=True,
        )

    asyncio.run(_seed())

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        client.get("/health")
        # The backfill is a detached task that shutdown cancels, so wait until it has recorded
        # its marker instead of sleeping a fixed time (a slow CI runner needs more than 0.5 s).
        deadline = time.monotonic() + 15
        while (time.monotonic() < deadline
               and not asyncio.run(audit_db.has_retract_backfill_run())):
            time.sleep(0.1)

    async def _check():
        marker = await audit_db.has_retract_backfill_run()
        snap = await audit_db.get_snapshot_by_index("leaky", 1)
        return marker, snap

    marker, snap = asyncio.run(_check())
    assert marker is True
    assert _BACKFILL_SECRET not in snap["content_snapshot"]
    assert "[REDACTED]" in snap["content_snapshot"]


def test_server_startup_skips_backfill_when_marker_already_set(tmp_wiki):
    """A second server startup against a wiki that already completed the backfill
    must not even call list_retracted_slugs() — has_retract_backfill_run() short-
    circuits in the lifespan handler before _run_retract_backfill_once is invoked
    at all."""
    import time
    from synthadoc.integration.http_server import create_app

    audit_db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")

    async def _seed():
        await audit_db.init()
        await audit_db.record_retract_backfill_completed()

    asyncio.run(_seed())

    with patch.object(AuditDB, "list_retracted_slugs", AsyncMock()) as mock_list:
        with TestClient(create_app(wiki_root=tmp_wiki)) as client:
            client.get("/health")
            time.sleep(0.5)

    mock_list.assert_not_called()


def test_server_startup_checks_backfill_marker_before_worker_tasks(tmp_wiki):
    """The marker-check-and-task-creation block must run BEFORE the worker/
    scheduler/scan_loop tasks are created in the lifespan handler, so that a
    raise from has_retract_backfill_run() (e.g. a DB error) leaves nothing
    already-created to leak. Confirmed two ways: (1) the lifespan startup
    exception propagates out of the TestClient context manager, exactly like
    any other startup failure, rather than being swallowed; (2) _worker_loop
    -- which is only reached once worker/scheduler/scan_loop creation lines
    run -- is never invoked."""
    from synthadoc.integration.http_server import create_app
    import synthadoc.integration.http_server as http_server_mod

    audit_db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    asyncio.run(audit_db.init())

    worker_called = False
    orig_worker_loop = http_server_mod._worker_loop

    async def _tracking_worker_loop(*args, **kwargs):
        nonlocal worker_called
        worker_called = True
        return await orig_worker_loop(*args, **kwargs)

    with patch.object(
        AuditDB, "has_retract_backfill_run", AsyncMock(side_effect=RuntimeError("db boom")),
    ), patch.object(http_server_mod, "_worker_loop", _tracking_worker_loop):
        with pytest.raises(RuntimeError, match="db boom"):
            with TestClient(create_app(wiki_root=tmp_wiki)):
                pass

    assert worker_called is False


def test_analyse_endpoint_reports_a_tls_failure(tmp_wiki):
    """POST /analyse returns 502 with the reason, not an analysis of nothing."""
    from synthadoc.integration.http_server import create_app
    from synthadoc.errors import TlsConnectionError

    error = TlsConnectionError("https://intranet.example/p",
                               "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.agents.skill_agent.SkillAgent.extract", new=AsyncMock(side_effect=error)), \
         patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": "https://intranet.example/p"})

    assert resp.status_code == 502
    assert "certificate verification failed" in resp.json()["detail"]


def test_analyse_endpoint_reports_a_missing_transcript(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    from synthadoc.errors import TranscriptUnavailableError

    url = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    error = TranscriptUnavailableError(url, "the video is private or deleted")
    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.agents.skill_agent.SkillAgent.extract", new=AsyncMock(side_effect=error)), \
         patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": url})

    assert resp.status_code == 422
    assert "private or deleted" in resp.json()["detail"]


def test_retract_apply_masks_staged_candidate(tmp_wiki):
    """candidate_slugs masks the staged copy under wiki/candidates/ and leaves the live page."""
    from synthadoc.integration.http_server import create_app

    wiki_dir = tmp_wiki / "wiki"
    cand_dir = wiki_dir / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    secret = "sk-live-aBc123XyZ999000111"
    (cand_dir / "staged.md").write_text(
        f"---\nstatus: candidate\n---\n# Staged\n\napi_key: {secret}\n", encoding="utf-8")
    (wiki_dir / "staged.md").write_text(
        f"---\nstatus: active\n---\n# Live\n\napi_key: {secret}\n", encoding="utf-8")
    cfg_dir = tmp_wiki / ".synthadoc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        "[security]\nsensitive_scan_enabled = true\n", encoding="utf-8")

    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        resp = client.post("/retract/apply", json={"slugs": [], "candidate_slugs": ["staged"]})
        bad = client.post("/retract/apply", json={"slugs": [], "candidate_slugs": ["a/b"]})
    assert resp.status_code == 200, resp.json()
    assert resp.json()["pages_masked"] == 1
    assert secret not in (cand_dir / "staged.md").read_text(encoding="utf-8")
    assert secret in (wiki_dir / "staged.md").read_text(encoding="utf-8")
    assert bad.status_code == 404


def test_analyse_endpoint_passes_on_a_sites_rate_limit(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    from synthadoc.errors import SiteRateLimited

    error = SiteRateLimited("busy.example", "https://busy.example/p", 90)
    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.agents.skill_agent.SkillAgent.extract", new=AsyncMock(side_effect=error)), \
         patch("synthadoc.providers.make_provider", return_value=AsyncMock()):
        with TestClient(app) as client:
            resp = client.post("/analyse", json={"source": "https://busy.example/p"})

    assert resp.status_code == 429
    assert resp.headers["retry-after"] == "90" and "busy.example" in resp.json()["detail"]
