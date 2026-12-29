# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response
from synthadoc.core import pending_sources
from synthadoc.auth import peers
from synthadoc.auth.authenticator import ApiKeyAuthenticator, SessionAuthenticator
from synthadoc.auth.jobs import job_or_404, visible_jobs
from synthadoc.auth.limiter import BadKeyLimiter
from synthadoc.auth.middleware import AuthMiddleware
from synthadoc.auth.scope_map import FORCE_NEEDS_OPERATE
from synthadoc.auth.path_view import hide_server_paths
from synthadoc.auth.principal import principal_of
from synthadoc.auth.sessions import (
    audit_admin_read, authorize_session, mask_messages, mask_session_rows, may_confirm,
)
from synthadoc.integration.request_guard import LOOPBACK_NAMES, RequestGuard
from synthadoc.security.headers import SecurityHeadersMiddleware
from synthadoc.core.domain_guard import load_blocked_domains
from synthadoc.core.source_guard import REFUSAL as PROTECTED_REFUSAL, is_protected_source
from synthadoc.core.graph_views import cluster_detail, cluster_overview, enrich_graph
from synthadoc.utils import load_yaml, split_frontmatter
from synthadoc.agents.content_health_scanner import REPORT_ONLY_ISSUE_TYPES
from synthadoc.core.queue import JobStatus, QueueFull
from synthadoc.security.redact import redact_obj, redact_text, source_url_warnings
from synthadoc.storage.wiki import SYSTEM_PAGE_SLUGS
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator, model_validator
from typing import Optional

import logging
import re
import shutil
import tomllib

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MB


def _install_win32_conn_reset_filter() -> None:  # pragma: no cover
    """Downgrade spurious ConnectionResetError noise from asyncio on Windows.

    When a client abruptly closes a TCP connection (RST instead of FIN),
    Windows IOCP raises ConnectionResetError inside the cleanup callback
    _ProactorBasePipeTransport._call_connection_lost.  Python's asyncio logs
    this at ERROR level even though no request is dropped and nothing is wrong.
    We install a tight exception handler that downgrades only this specific case
    to DEBUG (still visible via --verbose / log file) and forwards everything
    else to the default handler unchanged.
    """
    loop = asyncio.get_event_loop()
    _prev = loop.get_exception_handler()

    def _handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, ConnectionResetError) and "_call_connection_lost" in context.get("message", ""):
            logger.debug("win32 socket closed by remote host (WinError 10054) — harmless")
            return
        if isinstance(exc, SystemExit) and exc.code == 0:
            # Clean shutdown via POST /shutdown — not an error
            return
        if _prev:
            _prev(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)


def _install_shutdown_noise_filter() -> None:
    """Suppress CancelledError/KeyboardInterrupt tracebacks from uvicorn.error on Ctrl+C.

    On Python 3.14, uvicorn's signal re-raise interacts with Starlette's lifespan
    receive queue in a way that produces a CancelledError traceback logged at ERROR
    level — even though the server shut down cleanly.  The filter drops only these
    expected shutdown exceptions so the console stays quiet on normal Ctrl+C.
    """
    class _Filter(logging.Filter):
        _shutdown_types = (asyncio.CancelledError, KeyboardInterrupt)
        # uvicorn sometimes logs the full traceback as message text with no exc_info
        _shutdown_msg_markers = ("asyncio.exceptions.CancelledError", "asyncio.CancelledError")

        def filter(self, record: logging.LogRecord) -> bool:
            if record.exc_info and record.exc_info[0] is not None:
                if issubclass(record.exc_info[0], self._shutdown_types):
                    return False
                # ASGI protocol violation caused by SSE connections (query stream or
                # MCP /mcp/sse) that are still open when the server shuts down.
                # uvicorn cancels the task → CancelledError propagates through the
                # SSE generator → Starlette's error middleware tries to send a 500
                # response → uvicorn rejects it because headers were already sent.
                # This is always benign: the connection is already being torn down.
                if issubclass(record.exc_info[0], RuntimeError):
                    exc_val = record.exc_info[1]
                    if exc_val is not None and "Expected ASGI message" in str(exc_val):
                        return False
            if record.levelno >= logging.ERROR:
                msg = record.getMessage()
                if any(msg.rstrip().endswith(m) for m in self._shutdown_msg_markers):
                    return False
                if "Expected ASGI message" in msg and "http.response" in msg:
                    return False
            return True

    logging.getLogger("uvicorn.error").addFilter(_Filter())


# Provider-switching hint appended to error messages for quota / rate-limit errors.
# Defined once here so it stays consistent across all HTTP error handlers.
_SWITCH_PROVIDER_HINT = (
    "Switch to another provider by editing [agents] in .synthadoc/config.toml "
    "and restarting the server "
    "(options: anthropic, openai, gemini, groq, minimax, deepseek, ollama)."
)


def _classify_llm_error(exc: Exception) -> "HTTPException | None":
    """Return a meaningful HTTPException for known LLM API error codes, or None."""
    from synthadoc.errors import (
        DailyQuotaExhaustedException, CodingToolQuotaExhaustedException,
        CodingToolPermanentError, MissingApiKeyError,
    )
    if isinstance(exc, MissingApiKeyError):
        return HTTPException(
            status_code=401,
            detail=f"API key not configured: {exc}",
        )
    # RuntimeError raised by CodingToolCLIProvider._parse_output (claude-code / opencode)
    # carries the tool's own error message — surface it without a stack trace.
    if isinstance(exc, RuntimeError):
        msg = str(exc)
        if msg.startswith(("opencode: ", "claude: ")):
            return HTTPException(
                status_code=503,
                detail=f"Coding tool error: {msg}. Check your opencode/claude-code configuration and environment variables.",
            )
    if isinstance(exc, DailyQuotaExhaustedException):
        return HTTPException(
            status_code=503,
            detail=f"Daily quota exhausted for {exc.provider} — no requests possible until midnight UTC. {_SWITCH_PROVIDER_HINT}",
        )
    if isinstance(exc, CodingToolQuotaExhaustedException):
        return HTTPException(
            status_code=503,
            detail=f"Coding tool quota exhausted — {exc}. {_SWITCH_PROVIDER_HINT}",
        )
    if isinstance(exc, CodingToolPermanentError):
        return HTTPException(
            status_code=503,
            detail=f"Coding tool permanent error — {exc}. {_SWITCH_PROVIDER_HINT}",
        )

    # openai/anthropic SDKs set status_code directly on the exception;
    # httpx.HTTPStatusError (used by OllamaProvider) stores it on exc.response.
    code = getattr(exc, "status_code", None)
    if code is None:
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", None)

    if code == 401:
        msg = str(exc)
        if "deepseek" in msg.lower() or "api.deepseek.com" in msg.lower():
            var = "DEEPSEEK_API_KEY"
        elif "minimax" in msg.lower():
            var = "MINIMAX_API_KEY"
        elif "groq" in msg.lower():
            var = "GROQ_API_KEY"
        elif "generativelanguage" in msg.lower() or "gemini" in msg.lower():
            var = "GEMINI_API_KEY"
        elif "anthropic" in msg.lower():
            var = "ANTHROPIC_API_KEY"
        elif "openai" in msg.lower():
            var = "OPENAI_API_KEY"
        else:
            var = "your provider's API key env var"
        return HTTPException(
            status_code=401,
            detail=f"LLM provider rejected the API key (401). Check that {var} is set correctly and restart the server.",
        )
    if code == 402:
        body = getattr(exc, "body", None) or {}
        err_msg = ""
        if isinstance(body, dict):
            err_msg = body.get("error", {}).get("message", "")
        detail = err_msg or "Insufficient balance"
        return HTTPException(
            status_code=402,
            detail=f"LLM provider payment required (402): {detail}. Top up your account balance at your provider's billing page and retry.",
        )
    if code == 403:
        body = getattr(exc, "body", None) or {}
        err_msg = ""
        if isinstance(body, dict):
            err_msg = body.get("error", {}).get("message", "")
        detail = err_msg or str(exc)
        return HTTPException(
            status_code=403,
            detail=f"LLM provider quota or permission error (403): {detail}. {_SWITCH_PROVIDER_HINT}",
        )
    if code == 400:
        body = getattr(exc, "body", None) or {}
        err_msg = ""
        if isinstance(body, dict):
            err_msg = body.get("error", {}).get("message", "")
        detail = err_msg or str(exc)
        return HTTPException(
            status_code=400,
            detail=f"LLM provider rejected the request (400): {detail}. Check your model name and provider configuration.",
        )
    if code == 413:
        body = getattr(exc, "body", None) or {}
        err_msg = ""
        if isinstance(body, dict):
            err_msg = body.get("error", {}).get("message", "")
        detail = err_msg or str(exc)
        return HTTPException(
            status_code=413,
            detail=f"LLM provider rejected request as too large (413): {detail}. "
                   f"Reduce context via max_source_chars in .synthadoc/config.toml, or {_SWITCH_PROVIDER_HINT}",
        )
    if code == 429:
        msg = str(exc)
        if "generativelanguage.googleapis.com" in msg or "gemini" in msg.lower():
            hint = f"Gemini free-tier quota exhausted. Wait for the daily reset or switch providers. {_SWITCH_PROVIDER_HINT}"
        elif "groq" in msg.lower():
            hint = f"Groq rate limit hit. Wait for the retry window or switch providers. {_SWITCH_PROVIDER_HINT}"
        elif "anthropic" in msg.lower():
            hint = f"Anthropic rate limit hit. Wait a moment or switch providers. {_SWITCH_PROVIDER_HINT}"
        elif "openai" in msg.lower():
            hint = f"OpenAI rate limit hit. Wait a moment or switch providers. {_SWITCH_PROVIDER_HINT}"
        else:
            hint = f"LLM provider rate limit hit. Wait a moment or switch providers. {_SWITCH_PROVIDER_HINT}"
        return HTTPException(
            status_code=429,
            detail=f"LLM quota exceeded (429). {hint}",
        )
    if code == 503:
        return HTTPException(
            status_code=503,
            detail="LLM provider temporarily overloaded (503). Retry in a moment.",
        )
    if code == 529:
        return HTTPException(
            status_code=503,
            detail="LLM provider temporarily overloaded (529). Retry in a moment.",
        )
    return None
_WORKER_POLL_SECONDS = 2
_SESSION_PURGE_INTERVAL_SECONDS = 3600
_HISTORY_OVERFLOW_NOTICE = (
    "Earlier conversation has been summarized to stay within context limits. "
    "To retain more context, increase conversation_history_turns in "
    ".synthadoc/config.toml."
)
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_FM_RE = re.compile(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)


class ContentSizeLimitMiddleware:
    """Reject requests whose body exceeds the configured limit.

    Checks Content-Length header first (fast path). For chunked transfers that
    omit Content-Length, counts bytes as they arrive and rejects mid-stream.
    """

    def __init__(self, app, max_bytes: int = _MAX_BODY_BYTES) -> None:
        self.app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        # An MCP *stream* (GET) is long-lived and has no body, so it is not counted; a POST
        # to /mcp (a message) is capped like every other request.
        skipped = (scope["type"] == "http" and scope.get("path", "").startswith("/mcp")
                   and scope.get("method", "").upper() != "POST")
        if scope["type"] == "http" and not skipped:
            headers = dict(scope.get("headers", []))
            content_length = headers.get(b"content-length")
            if content_length is not None:
                if int(content_length) > self._max_bytes:
                    response = Response(content="Request body too large", status_code=413)
                    await response(scope, receive, send)
                    return
            else:
                # Chunked transfer body check: only applies to request methods that
                # carry a body (POST/PUT/PATCH).  GET/HEAD/DELETE have no body; buffering
                # them would intercept SSE disconnect receive() calls and prematurely
                # terminate streaming responses.
                method = scope.get("method", "").upper()
                if method in ("POST", "PUT", "PATCH"):
                    total = 0
                    messages: list = []
                    while True:
                        message = await receive()
                        total += len(message.get("body", b""))
                        if total > self._max_bytes:
                            response = Response(content="Request body too large", status_code=413)
                            await response(scope, receive, send)
                            return
                        messages.append(message)
                        if not message.get("more_body", False):
                            break
                    idx = 0

                    async def _replay():
                        nonlocal idx
                        if idx < len(messages):
                            msg = messages[idx]
                            idx += 1
                            return msg
                        return {"type": "http.disconnect"}

                    await self.app(scope, _replay, send)
                    return
        await self.app(scope, receive, send)


class QueryRequest(BaseModel):
    question: str
    save: bool = False
    timeout_seconds: int = 60
    no_cache: bool = False

    @field_validator("question")
    @classmethod
    def question_not_empty(cls, v):
        if not v.strip():
            raise ValueError("question must not be empty")
        return v


class IngestRequest(BaseModel):
    source: str
    force: bool = False
    refresh: bool = False      # this URL changed: stage a new version of its pages
    max_results: int | None = None
    max_source_chars: int | None = None   # overrides [ingest] max_source_chars for this run

    @field_validator("source")
    @classmethod
    def source_not_empty(cls, v):
        if not v.strip():
            raise ValueError("source must not be empty")
        return v


class LintRequest(BaseModel):
    scope: str = "all"
    auto_resolve: bool = False
    adversarial: bool = True
    lifecycle: bool = True
    check_url_availability: Optional[bool] = None  # None = use server config


class AgentIngestRequest(BaseModel):
    source_path: str


class ActionConfirmRequest(BaseModel):
    session_id: str
    run_id: str
    confirmed: bool


class ScopedConfirmRequest(BaseModel):
    session_id: str
    run_id: str
    confirmed: bool
    mode: str = "blocks"               # "blocks" or "page"; default "blocks" is safe
    included_block_ids: list[str] = []
    page_body: str | None = None


class ScaffoldRequest(BaseModel):
    domain: str

    @field_validator("domain")
    @classmethod
    def domain_not_empty(cls, v):
        if not v.strip():
            raise ValueError("domain must not be empty")
        return v


class ContextBuildRequest(BaseModel):
    goal: str
    token_budget: int | None = None   # falls back to cfg.query.context_token_budget


class AnalyseRequest(BaseModel):
    source: str

    @field_validator("source")
    @classmethod
    def source_not_empty(cls, v):
        if not v.strip():
            raise ValueError("source must not be empty")
        return v


class StagingPolicyRequest(BaseModel):
    policy: str
    confidence_min: str | None = None


class LifecycleTransitionRequest(BaseModel):
    slug: str
    to_state: str
    reason: str
    superseded_by: Optional[str] = None


class CandidateDecisionRequest(BaseModel):
    version: Optional[str] = None      # of the text the caller read; see GET /candidates/{slug}


class RollbackRequest(BaseModel):
    index: int
    reason: str


class SnapshotRequest(BaseModel):
    content: str
    reason: str = "manual edit detected by Obsidian plugin"


class RetractApplyRequest(BaseModel):
    slugs: list[str]
    candidate_slugs: list[str] = []   # staged pages under wiki/candidates/


class PurgeEventsRequest(BaseModel):
    keep_latest: Optional[int] = None
    before_date: Optional[str] = None

    @field_validator("before_date")
    @classmethod
    def _validate_date_format(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("before_date must be in YYYY-MM-DD format")
        return v

    @model_validator(mode="after")
    def _exactly_one(self) -> "PurgeEventsRequest":
        has_keep = self.keep_latest is not None
        has_date = self.before_date is not None
        if has_keep == has_date:   # both set or neither set
            raise ValueError("Exactly one of keep_latest or before_date must be provided")
        return self


class ExportRequest(BaseModel):
    format: str
    status_filter: str = "all"
    context_pack: str | None = None


class CitationFaithfulnessRequest(BaseModel):
    page_slug: Optional[str] = None
    dry_run: bool = False
    stale_only: bool = False  # only run for stale slugs (per cache)


class RetrieveRequest(BaseModel):
    question: str
    sub_questions: list[str] = []
    top_k: int = 10


class CrossWikiQueryRequest(BaseModel):
    question: str
    history: list[dict] = []
    no_cache: bool = False


def resolve_display_name(cfg, wiki_root: Path) -> str:
    """Label shown in the web UI sidebar.

    Precedence: SYNTHADOC_WIKI_NAME env var, then ``[wiki] display_name`` in
    config.toml, then the wiki folder name. Docker mounts every wiki at /wiki,
    so the folder name alone cannot tell deployments apart. Display only —
    CLI/registry identity stays ``wiki_root.name``.
    """
    env = os.environ.get("SYNTHADOC_WIKI_NAME", "").strip()
    if env:
        return env
    cfg_name = (getattr(getattr(cfg, "wiki", None), "display_name", "") or "").strip()
    return cfg_name or wiki_root.name


_FREE_TEXT_ERRORS = frozenset({"value_error", "assertion_error"})


def _validation_body(errors) -> dict:
    """The 422 body for a rejected request: where each error is and what kind it is. FastAPI's
    default also returns the rejected value (``input``) and the error context, which would send
    a URL with a token, or a password typed into the wrong field, back to the caller and into
    anything that records responses. A message is kept only for the built-in error kinds; a
    validator's own ``ValueError`` text may quote what it was given."""
    shaped = []
    for err in errors:
        kind = str(err.get("type", "invalid"))
        msg = "Invalid value" if kind in _FREE_TEXT_ERRORS else str(err.get("msg", "Invalid value"))
        shaped.append({"type": kind, "loc": [str(p) if isinstance(p, str) else p
                                              for p in err.get("loc", ())], "msg": msg})
    return {"detail": shaped}


async def retrieve_pages(orch, question: str, sub_questions: list[str], top_k: int) -> dict:
    """Retrieval for cross-wiki: BM25 (fused with embeddings when enabled), active pages only,
    no LLM. The ``/retrieve`` route and a coordinator reading its own wiki both call this."""
    from synthadoc.cli._wiki import extract_purpose_summary
    from synthadoc.storage.wiki import LifecycleState
    from synthadoc.storage.search import merge_results
    top_k = min(max(top_k, 1), 20)
    search = orch._search
    store = orch._store
    queries = sub_questions if sub_questions else [question]
    candidates = merge_results(
        [await search.hybrid_search(q.split(), top_n=top_k) for q in queries], top_k)
    pages = []
    for r in candidates:
        page = store.read_page(r.slug)
        if page and page.status == LifecycleState.ACTIVE:
            pages.append({
                "slug": r.slug,
                "title": page.title,
                "score": r.score,
                "content": page.content[:8000],
            })
    return {
        "wiki_name": orch._root.name,
        "pages": pages,
        "purpose_summary": extract_purpose_summary(orch._root) or None,
        "routing_warning": "",
    }


def _make_cross_wiki_agent(app: FastAPI, scopes: frozenset[str] = frozenset()) -> "CrossWikiQueryAgent":
    """Construct a CrossWikiQueryAgent from the app's live state."""
    from synthadoc.agents.cross_wiki_query_agent import CrossWikiQueryAgent
    from synthadoc.cli._wiki import read_registry_all
    from synthadoc.providers import make_provider
    orch = app.state.orch
    registry = read_registry_all()
    own_wiki_name = orch._root.name
    provider = make_provider("query", orch._cfg)
    gap_score_threshold = getattr(getattr(orch._cfg, "query", None), "gap_score_threshold", 2.0)

    async def own_retrieve(question: str, sub_questions: list[str]) -> dict:
        return await retrieve_pages(orch, question, sub_questions, 10)

    return CrossWikiQueryAgent(
        provider=provider,
        registry=registry,
        own_wiki_name=own_wiki_name,
        orchestrator=orch,
        gap_score_threshold=gap_score_threshold,
        wiki_root=orch._root,
        own_retrieve=own_retrieve,
        scopes=scopes,
        allow_plain_http=bool(getattr(orch._cfg.server, "allow_plain_http", False)),
    )


async def _cw_fetch_peer_epochs(
    registry: dict,
    own_wiki_name: str,
    own_epoch: int,
    http_timeout: float = 5.0,
    headers: dict[str, dict[str, str]] | None = None,
) -> dict[str, int]:
    """Return {wiki_name: epoch} for all registered wikis.

    The coordinator's epoch is read directly (no HTTP).  All peer epochs are
    fetched in parallel via GET /epoch.  Any peer that is offline, not linked or refusing gets epoch -1, which
    produces a distinct cache key so its offline state is itself cached and a
    returning-online peer immediately gets a fresh key.
    """
    import asyncio as _asyncio
    import httpx as _httpx
    from synthadoc.auth.peers import is_loopback_url
    from synthadoc.cli._local import verify_for
    from synthadoc.cli._wiki import peer_base_url as _peer_base_url

    epochs: dict[str, int] = {own_wiki_name: own_epoch}

    async def _fetch_one(name: str, base_url: str) -> tuple[str, int]:
        try:
            async with _httpx.AsyncClient(timeout=http_timeout, verify=verify_for(base_url),
                                          trust_env=not is_loopback_url(base_url)) as client:
                resp = await client.get(f"{base_url}/epoch", headers=(headers or {}).get(name) or None)
                resp.raise_for_status()
                return name, int(resp.json().get("epoch", -1))
        except Exception:
            return name, -1

    peers = [
        (name, _peer_base_url(entry))
        for name, entry in registry.items()
        if "port" in entry and name != own_wiki_name
    ]
    if peers:
        for name, ep in await _asyncio.gather(*[_fetch_one(n, u) for n, u in peers]):
            epochs[name] = ep
    return epochs


def _cw_cache_key(q: str, peer_epochs: dict[str, int], model: str) -> str:
    """Stable cache key incorporating every participating wiki's epoch.

    Any ingest on any registered wiki changes at least one epoch value →
    different key → automatic cache miss.  Offline peers contribute epoch -1,
    which is distinct from any valid epoch, so their offline state is cached
    separately from their online state.
    """
    import hashlib as _hashlib
    import json as _json
    normalized = " ".join(q.lower().split())
    epoch_part = _json.dumps(peer_epochs, sort_keys=True)
    payload = f"cross-wiki|{normalized}|{epoch_part}|{model}"
    return _hashlib.sha256(payload.encode()).hexdigest()[:32]


async def _cw_cache_read(key: str, orch) -> dict | None:
    try:
        return await orch._cache.get_query(key)
    except Exception:
        return None


async def _cw_cache_write(key: str, orch, result) -> None:
    try:
        await orch._cache.set_query(key, orch._wiki_epoch, {
            "answer": result.answer,
            "citations": result.citations,
            "knowledge_gap": result.knowledge_gap,
            "suggested_searches": getattr(result, "suggested_searches", []),
            "cross_wiki_searched": result.cross_wiki_searched,
            "cross_wiki_offline": result.cross_wiki_offline,
            "cross_wiki_unlinked": result.cross_wiki_unlinked,
            "cross_wiki_skipped": result.cross_wiki_skipped,
            "cross_wiki_skip_reason": result.cross_wiki_skip_reason,
            "routing_warning": result.routing_warning,
        })
    except Exception:
        pass  # non-fatal



_SUGGESTION_URL_RE = re.compile(r"^https?://([^/]+)", re.IGNORECASE)


def _filter_blocked_suggestions(suggestions: list[str], blocked: set[str]) -> list[str]:
    """Remove URL suggestions whose domain is in the blocked set; keep search queries."""
    if not blocked:
        return suggestions
    filtered = []
    for s in suggestions:
        m = _SUGGESTION_URL_RE.match(s)
        if m:
            domain = m.group(1).lower()
            if domain in blocked or domain.removeprefix("www.") in blocked:
                continue
        filtered.append(s)
    return filtered


def _parse_retry_after(exc: Exception, default: float = 60.0) -> float:
    """Parse 'Please try again in Xm Y.Zs' from a rate-limit error message."""
    m = re.search(r"Please try again in (?:(\d+)m\s*)?(\d+(?:\.\d+)?)s", str(exc))
    if m:
        return float(m.group(1) or 0) * 60 + float(m.group(2))
    return default


def _request_server_stop(state) -> None:
    """Stop every listener (``serve`` installs ``stop_listeners``: the admin one first), or
    the single uvicorn server when this app is run another way."""
    stop = getattr(state, "stop_listeners", None)
    if stop is not None:
        stop()
    else:
        state.uvicorn_server.should_exit = True


async def _get_job_or_404(queue: "JobQueue", job_id: str) -> "Job":
    """Fetch a job by ID from the queue, raising HTTP 404 if it does not exist."""
    job = await queue.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    return job


def _job_to_dict(j: "Job") -> dict:
    """Serialize a Job to the standard API response shape.

    Redacted at the output boundary so jobs stored before redaction existed (raw
    errors, source URLs carrying tokens) never reach a client unmasked.
    """
    return redact_obj({
        "id": j.id,
        "status": j.status,
        "operation": j.operation,
        "created_at": str(j.created_at),
        "payload": j.payload,
        "error": j.error,
        "result": j.result,
        "progress": j.progress,
        "submitter": j.submitter,
    })


def _assert_job_retryable(job: "Job") -> "str | None":
    """Return a warning string for SKIPPED jobs, or raise HTTPException for non-retryable statuses.

    Retryable: FAILED, CANCELLED, SKIPPED (with a warning).
    Non-retryable: COMPLETED, IN_PROGRESS, DEAD, PENDING.
    """
    from synthadoc.core.queue import JobStatus
    _RETRYABLE = {JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.SKIPPED}
    if job.status in _RETRYABLE:
        if job.status == JobStatus.SKIPPED:
            return (
                f"Job {job.id!r} was previously skipped (e.g. domain auto-blocked). "
                "Resolve the underlying issue first or it will be skipped again."
            )
        return None
    if job.status == JobStatus.COMPLETED:
        detail = f"Job {job.id!r} already completed successfully — retrying would cause a duplicate ingest"
    elif job.status == JobStatus.IN_PROGRESS:
        detail = f"Job {job.id!r} is currently running — wait for it to finish before retrying"
    elif job.status == JobStatus.DEAD:
        detail = f"Job {job.id!r} is permanently dead and cannot be retried"
    elif job.status == JobStatus.PENDING:
        detail = f"Job {job.id!r} is already pending"
    else:
        detail = f"Job {job.id!r} has status '{job.status}' and cannot be retried"
    raise HTTPException(status_code=409, detail=detail)


async def _prune_stale_session_state(audit, session_state: dict) -> int:
    """Remove in-memory session state entries that no longer exist in the audit DB.

    Called from the hourly purge block so _session_state mirrors the DB lifetime:
    once a session is deleted from chat_sessions, its RAM entry is evicted too.
    Returns the number of entries removed.
    """
    active_ids = await audit.list_all_session_ids()
    # Build the stale list first to avoid mutating the dict while iterating over it
    stale_keys = [k for k in session_state if k not in active_ids]
    for k in stale_keys:
        del session_state[k]
    return len(stale_keys)


async def _worker_loop(orch, session_state: dict, audit_db) -> None:
    """Background task: poll jobs.db and execute pending jobs."""
    sleep_secs = _WORKER_POLL_SECONDS
    _last_purge_time: float = 0.0
    while True:
        try:
            job = await orch.queue.dequeue()
            sleep_secs = _WORKER_POLL_SECONDS  # reset after a successful dequeue
            if job:
                if job.operation == "ingest":
                    source = job.payload.get("source", "")
                    force = job.payload.get("force", False)
                    bust_cache = job.payload.get("bust_cache", force)
                    max_results = job.payload.get("max_results")
                    max_source_chars = job.payload.get("max_source_chars")
                    # A pre-migration job has no submitter — fall back to local:local,
                    # the one conversion point for this case (step 8, 7b-3).
                    job_coro = orch._run_ingest(job.id, source, auto_confirm=True, force=force,
                                                refresh=job.payload.get("refresh", False),
                                                submitter=job.submitter or "local:local",
                                                bust_cache=bust_cache,
                                                max_results=max_results,
                                                max_source_chars=max_source_chars)
                elif job.operation == "lint":
                    scope = job.payload.get("scope", "all")
                    slug = job.payload.get("slug")
                    auto_resolve = job.payload.get("auto_resolve", False)
                    adversarial = job.payload.get("adversarial", True)
                    lifecycle = job.payload.get("lifecycle", True)
                    check_url_availability = job.payload.get("check_url_availability")  # None = use config
                    job_coro = orch._run_lint(
                        job.id, scope=scope, slug=slug,
                        auto_resolve=auto_resolve, adversarial=adversarial,
                        lifecycle=lifecycle,
                        check_url_availability=check_url_availability,
                        keep_warnings=job.payload.get("keep_warnings", False),
                    )
                elif job.operation == "scaffold":
                    domain = job.payload.get("domain", "")
                    job_coro = orch._run_scaffold(job.id, domain=domain)
                elif job.operation == "faithfulness":
                    page_slug = job.payload.get("page_slug")
                    stale_only = job.payload.get("stale_only", False)
                    job_coro = orch._run_faithfulness(
                        job.id, page_slug=page_slug, stale_only=stale_only
                    )
                else:
                    job_coro = None
                if job_coro is not None:
                    _timeout = orch._cfg.server.job_timeout_seconds
                    try:
                        await asyncio.wait_for(job_coro, timeout=_timeout)
                    except asyncio.TimeoutError:
                        logger.error(
                            "Job %s (%s) exceeded %ss timeout — marking dead",
                            job.id, job.operation, _timeout,
                        )
                        await orch.queue.fail_permanent(
                            job.id, f"timed out after {_timeout}s"
                        )
                    else:
                        # Coroutine finished without timeout.
                        # Post-ingest: scan touched pages for newly introduced sensitive data.
                        if job.operation == "ingest":
                            try:
                                await _retract_touched_pages(job.id, orch, audit_db)
                            except Exception:  # noqa: BLE001
                                logger.exception(
                                    "[retract] post-ingest scan failed for job %s", job.id
                                )
        except Exception as exc:
            known = _classify_llm_error(exc)
            if known and known.status_code == 503 and (
                "Daily quota" in (known.detail or "") or "Coding tool quota" in (known.detail or "")
            ):
                # Quota exhausted — no point retrying pending jobs until the user
                # tops up credits or waits for the reset. Log once and keep polling.
                logger.error("Quota exhausted — pending jobs will fail. %s", known.detail)
                sleep_secs = _WORKER_POLL_SECONDS
            elif known and known.status_code == 429:
                sleep_secs = _parse_retry_after(exc)
                logger.warning(
                    "Rate limit hit in worker — pausing %.0f s before next job. "
                    "(%d pending jobs will wait.) %s",
                    sleep_secs,
                    len([j for j in asyncio.all_tasks() if not j.done()]),
                    known.detail,
                )
            else:
                logger.exception("Worker loop error — job recorded in jobs.db; continuing")
                sleep_secs = _WORKER_POLL_SECONDS

        # Periodic session purge — throttled to once per hour
        if time.monotonic() - _last_purge_time >= _SESSION_PURGE_INTERVAL_SECONDS:
            try:
                _retention = orch._cfg.chat.session_retention_days
                if _retention > 0:
                    _purged = await orch._audit.purge_old_sessions(_retention)
                    if _purged:
                        logger.info("Purged %d stale sessions.", _purged)
                # Prune in-memory session state to match DB — removes entries for
                # sessions that have been deleted from the DB (or were never persisted).
                _pruned = await _prune_stale_session_state(orch._audit, session_state)
                if _pruned:
                    logger.debug("Pruned %d stale session_state entries.", _pruned)
                _last_purge_time = time.monotonic()
            except Exception as _pe:
                logger.error("Session purge failed: %s", _pe)

        await asyncio.sleep(sleep_secs)


async def _retract_touched_pages(job_id: str, orch, audit_db) -> None:
    """Scan pages written by a completed ingest job and redact any sensitive data.

    Called by the worker loop immediately after a successful ingest.  Only
    touches the pages listed in the job result (pages_created + pages_updated),
    so the scan is always O(pages ingested), not O(wiki size).

    No-ops when ``security.sensitive_scan_enabled`` is not True.
    """
    from synthadoc.core.retract import SensitiveScanner, apply_retract, apply_retract_candidates

    if not orch._cfg.security.sensitive_scan_enabled:
        logger.debug("[retract] post-ingest scan skipped — sensitive_scan_enabled is off")
        return

    job = await orch._queue.get_job(job_id)
    if job is None:
        logger.debug("[retract] post-ingest scan skipped — job %s not found", job_id)
        return
    if job.status != "completed":
        logger.debug(
            "[retract] post-ingest scan skipped — job %s status=%s", job_id, job.status
        )
        return

    result = job.result or {}
    touched = list(result.get("pages_created", [])) + list(result.get("pages_updated", []))
    if not touched:
        logger.debug("[retract] post-ingest scan skipped — no pages in job result (job %s)", job_id)
        return

    scanner = SensitiveScanner(orch._cfg.security)
    logger.info(
        "[retract] post-ingest scan: checking %d page(s) from job %s",
        len(touched), job_id,
    )
    result = await apply_retract(orch._store, audit_db, orch._root, scanner, touched)
    # Staged pages are listed with the live ones; a slug with no staged file is skipped.
    staged = await apply_retract_candidates(audit_db, orch._root, scanner, touched)
    result.pages_masked += staged.pages_masked
    result.lines_changed += staged.lines_changed
    if result.pages_masked > 0:
        await orch.wiki_changed()
        logger.warning(
            "[retract] post-ingest: auto-masked %d page(s), %d line(s); "
            "%d snapshot(s), %d citation(s), %d sidecar(s) also redacted",
            result.pages_masked, result.lines_changed,
            result.snapshots_masked, result.citations_masked, result.sidecars_masked,
        )
    else:
        logger.info(
            "[retract] post-ingest scan complete — %d page(s) checked, no sensitive data found",
            len(touched),
        )


async def _run_sensitive_scan_loop(
    security_cfg,
    pages_dir: Path,
    queue,
    audit_db,
    orch,
) -> None:
    """Background task: auto-scan wiki pages for sensitive data on a schedule.

    ``pages_dir`` must point to the directory that holds wiki page .md files
    (i.e. ``wiki_root / "wiki"``).  Callers should pass the already-resolved
    path rather than re-deriving it here.

    ``pages_dir`` is still used directly to enumerate page files and compare
    their modification times; masking goes through ``orch._store``.

    ``orch`` supplies the ``WikiStorage`` instance passed to ``apply_retract()``
    (``orch._store``, rather than a separate instance), and invalidates
    the live cache (``wiki_changed()``) once per cycle, if anything was masked
    during that cycle.

    Disabled when security.sensitive_scan_enabled is False or absent.
    Pauses between pages and during active job-queue work to avoid
    interfering with ingest, lint, and scaffold jobs.

    Incremental by default: each cycle only scans pages whose modification
    time is newer than the previous cycle's recorded timestamp.  The first
    cycle (no prior record) scans the full wiki.
    """
    from synthadoc.core.retract import SensitiveScanner, apply_retract, apply_retract_candidates

    if security_cfg.sensitive_scan_enabled is None:
        # Key is absent from config.toml — feature not opted in; show one-time notice.
        print(
            "\n[synthadoc] Sensitive data auto-scan is available but not enabled.\n"
            "  To enable weekly background scanning, add to config.toml:\n"
            "    [security]\n"
            "    sensitive_scan_enabled = true\n"
        )
        return

    if not security_cfg.sensitive_scan_enabled:
        return

    scanner = SensitiveScanner(security_cfg)
    # Mask through the orchestrator's own store instance (and so its per-slug
    # lock registry) rather than constructing a separate WikiStorage here.
    store = orch._store
    interval_secs = security_cfg.scan_interval_days * 86400

    # Initial startup delay — let the server finish warming up.
    await asyncio.sleep(60)

    while True:
        pages_scanned = 0
        pages_with_matches = 0
        try:
            # Incremental: only scan pages modified since the last completed cycle.
            last_cycle = await audit_db.get_last_retract_cycle()
            cutoff_dt: "datetime | None" = None
            if last_cycle:
                raw_ts = last_cycle.get("timestamp", "")
                if raw_ts:
                    cutoff_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if cutoff_dt.tzinfo is None:
                        cutoff_dt = cutoff_dt.replace(tzinfo=timezone.utc)

            all_files = sorted(pages_dir.glob("*.md"), key=lambda p: p.stem)
            if cutoff_dt is not None:
                to_scan = [
                    p for p in all_files
                    if datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc) > cutoff_dt
                ]
                pages_skipped = len(all_files) - len(to_scan)
                if pages_skipped:
                    logger.debug(
                        "[retract] %d page(s) unchanged since last scan — skipped",
                        pages_skipped,
                    )
            else:
                to_scan = all_files
                pages_skipped = 0

            any_masked_this_cycle = False
            for page_path in to_scan:
                slug = page_path.stem
                # Pause while the job queue has pending work
                while await queue.has_pending_jobs():
                    await asyncio.sleep(5)

                if not page_path.exists():
                    await asyncio.sleep(0.1)
                    continue

                cycle_result = await apply_retract(store, audit_db, pages_dir.parent, scanner, [slug])
                pages_scanned += 1
                if cycle_result.pages_masked > 0:
                    pages_with_matches += 1
                    any_masked_this_cycle = True
                    logger.info(
                        "[retract] auto-masked %d line(s) in %s (%d snapshot(s), %d citation(s), %d sidecar(s) also redacted)",
                        cycle_result.lines_changed, slug,
                        cycle_result.snapshots_masked, cycle_result.citations_masked, cycle_result.sidecars_masked,
                    )
                await asyncio.sleep(0.1)

            # Staged pages (wiki/candidates/) get the same incremental pass.
            for cand_path in sorted((pages_dir / "candidates").glob("*.md"), key=lambda p: p.stem):
                if cutoff_dt is not None and datetime.fromtimestamp(
                        cand_path.stat().st_mtime, tz=timezone.utc) <= cutoff_dt:
                    continue
                while await queue.has_pending_jobs():
                    await asyncio.sleep(5)
                staged_result = await apply_retract_candidates(
                    audit_db, pages_dir.parent, scanner, [cand_path.stem])
                pages_scanned += 1
                if staged_result.pages_masked > 0:
                    pages_with_matches += 1
                    any_masked_this_cycle = True
                    logger.info("[retract] auto-masked %d line(s) in staged page %s",
                                staged_result.lines_changed, cand_path.stem)
                await asyncio.sleep(0.1)

            if any_masked_this_cycle:
                await orch.wiki_changed()

            next_run_at = (datetime.now(timezone.utc) + timedelta(seconds=interval_secs)).isoformat()
            skipped_note = f", {pages_skipped} unchanged/skipped" if pages_skipped else ""
            logger.info(
                "[retract] scan cycle complete — %d page(s) checked%s, %d with redactions; "
                "next cycle at %s",
                pages_scanned, skipped_note, pages_with_matches, next_run_at,
            )
            await audit_db.record_retract_cycle(
                pages_scanned=pages_scanned,
                pages_with_matches=pages_with_matches,
                next_run_at=next_run_at,
            )
        except Exception:  # noqa: BLE001
            next_run_at = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
            logger.exception("[retract] scan cycle error — retrying in 60 s")
            try:
                await audit_db.record_retract_cycle(
                    pages_scanned=pages_scanned,
                    pages_with_matches=pages_with_matches,
                    next_run_at=next_run_at,
                    error="scan cycle error — see server logs",
                )
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(60)
            continue

        await asyncio.sleep(interval_secs)


_graph_task: "asyncio.Task[None] | None" = None  # retained reference prevents GC cancellation

# Lowercase slug names that represent scaffold or config files.
# Applied to all lifecycle UI display endpoints so that vault-root config
# files (AGENTS, CLAUDE, GEMINI, ROUTING) and wiki/ scaffold pages
# (index, dashboard, overview, purpose, log) never appear in the
# Current States, Audit Log, or Content Snapshots tabs — regardless of
# what historical records the audit DB contains.
_SCAFFOLD_SLUG_LOWER: frozenset[str] = SYSTEM_PAGE_SLUGS | frozenset({
    "agents", "claude", "gemini", "routing", "readme",   # vault-root config files
})


def _find_dist_dir() -> Path:
    """Return the web-UI dist directory to serve.

    Prefers the committed package artifact; falls back to the source-tree
    dev build so ``synthadoc serve`` works in editable installs.
    """
    pkg = Path(__file__).parent.parent / "data" / "web-ui" / "dist"
    if (pkg / "index.html").is_file():
        return pkg
    return Path(__file__).parent.parent.parent / "web-ui" / "dist"




def _answering_names(wiki_root: Path, bind_host: str | None) -> set[str] | None:
    """The host names this server answers to, or ``None`` for any.

    Only a server bound to this machine can know them. A peer that lists this wiki under
    another name in the registry is allowed that name too.
    """
    if bind_host is None or bind_host.strip("[]").lower() not in LOOPBACK_NAMES:
        return None
    names = set(LOOPBACK_NAMES)
    from synthadoc.cli._wiki import read_registry_all
    try:
        for entry in read_registry_all().values():
            if entry.get("host") and Path(entry.get("path", "")) == wiki_root:
                names.add(str(entry["host"]))
    except Exception as exc:                                  # a broken registry adds nothing
        logger.warning("could not read the wiki registry: %s", exc)
    return names


def create_app(wiki_root: Path, max_body_bytes: int = _MAX_BODY_BYTES, enable_mcp: bool = True,
               bind_host: str | None = None) -> FastAPI:
    """*bind_host* is the address the server listens on; ``serve`` passes it so a
    loopback-only server can refuse unknown host names."""
    import os
    import synthadoc
    from synthadoc.config import load_config, STAGING_POLICIES, STAGING_CONFIDENCE_LEVELS
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.errors import ConfigError
    from synthadoc.storage.log import AuditDB as _AuditDB
    from synthadoc.storage.wiki import LifecycleState, TriggerSource

    # Expose wiki root so skills (e.g. web_search) can load the dynamic blocked-domains list
    os.environ["SYNTHADOC_WIKI_ROOT"] = str(wiki_root)

    try:
        cfg = load_config(project_config=wiki_root / ".synthadoc" / "config.toml")
    except ConfigError as exc:
        # Re-raise so callers that bypass serve.py (test harnesses, plugins,
        # future entry points) get a clean ConfigError rather than a raw
        # traceback originating deep inside load_config.
        raise ConfigError(exc.code, str(exc), exc.hint) from exc

    # Create Orchestrator here so MCP server can reference it at mount time.
    # init() is called inside the lifespan (requires event loop).
    orch = Orchestrator(wiki_root=wiki_root, config=cfg)

    # Read once: changing [auth] enforce needs a restart. Off means no auth state is touched.
    authenticator = ApiKeyAuthenticator(wiki_root) if cfg.auth.enforce else None
    session_authenticator = SessionAuthenticator(wiki_root) if cfg.auth.enforce else None
    from synthadoc.auth.admin_key import load_admin_authenticator
    admin_authenticator = load_admin_authenticator(wiki_root) if cfg.auth.enforce else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if sys.platform == "win32":
            _install_win32_conn_reset_filter()
        _install_shutdown_noise_filter()
        await orch.init()
        app.state.orch = orch
        app.state.confirm_registry = {}
        app.state.confirm_result_registry = {}
        app.state.confirm_owner_registry = {}  # run_id -> subject of the principal that started it
        # Share with orch so action agent's _run_orchestrate uses the same dicts
        orch._confirm_registry = app.state.confirm_registry
        orch._confirm_result_registry = app.state.confirm_result_registry
        orch._confirm_owner_registry = app.state.confirm_owner_registry
        from synthadoc.agents.hint_engine import HintEngine as _HE
        _HE.configure(wiki_root / "hints.json")

        from synthadoc.core.scheduler import run_scheduler_loop
        # orch.init() already created all tables in audit.db via self._audit.init();
        # no second init() call needed here.  Create audit_db before the worker
        # task so it can be passed for post-ingest sensitive-data scanning.
        audit_db = _AuditDB(wiki_root / ".synthadoc" / "audit.db")

        # Marker-check-and-task-creation runs BEFORE worker/scheduler/scan_loop
        # are created below: if has_retract_backfill_run() itself raises (e.g. a
        # DB error), no tasks have been created yet, so there's nothing to leak.
        from synthadoc.core.retract import _run_retract_backfill_once
        if not await audit_db.has_retract_backfill_run():
            retract_backfill = asyncio.create_task(
                _run_retract_backfill_once(
                    orch._store, audit_db, wiki_root, cfg.security,
                )
            )
        else:
            retract_backfill = None

        worker = asyncio.create_task(_worker_loop(orch, _session_state, audit_db))
        scheduler = asyncio.create_task(
            run_scheduler_loop(wiki_root.name, wiki_root, audit_db,
                               job_timeout_seconds=cfg.server.job_timeout_seconds,
                               enforce=cfg.auth.enforce, orch=orch)
        )
        scan_loop = asyncio.create_task(
            _run_sensitive_scan_loop(
                cfg.security, orch._store._root, orch._queue, audit_db, orch
            )
        )

        # Warns at start and then daily about keys with 14 days or less left.
        key_watch = None
        if cfg.auth.enforce:
            from synthadoc.auth import key_age
            key_watch = asyncio.create_task(key_age.watch_expiring_keys(wiki_root))
        # Warns daily when the TLS certificate is close to its end: the server reads it only at
        # start, so a renewal needs a restart.
        cert_watch = None
        if cfg.server.tls_cert:
            from synthadoc.auth import tls as _tls
            cert_watch = asyncio.create_task(_tls.watch_certificate(cfg))

        try:
            yield
        finally:
            worker.cancel()
            scheduler.cancel()
            scan_loop.cancel()
            if retract_backfill:
                retract_backfill.cancel()
            if key_watch is not None:
                key_watch.cancel()
            if cert_watch is not None:
                cert_watch.cancel()
            tasks_to_await = [worker, scheduler, scan_loop]
            if retract_backfill:
                tasks_to_await.append(retract_backfill)
            if key_watch is not None:
                tasks_to_await.append(key_watch)
            if cert_watch is not None:
                tasks_to_await.append(cert_watch)
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks_to_await, return_exceptions=True),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:  # pragma: no cover
                pass  # tasks didn't cancel in 5 s — proceed anyway
            if authenticator is not None:
                authenticator.close()
            if session_authenticator is not None:
                session_authenticator.close()
            await orch.close()

    app = FastAPI(title="synthadoc", version=synthadoc.__version__, lifespan=lifespan)

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def _rejected_request(request: Request, exc: RequestValidationError):
        errors = exc.errors()
        logger.info("rejected request %s %s: %s", request.method, request.url.path,
                    ", ".join(f"{'.'.join(str(p) for p in e.get('loc', ()))}:{e.get('type')}"
                              for e in errors[:5]))
        return JSONResponse(status_code=422, content=_validation_body(errors), headers=_NO_STORE)
    app.add_middleware(ContentSizeLimitMiddleware, max_bytes=max_body_bytes)
    # The last add_middleware call is outermost, so this one stays between the size limit and
    # CORS: preflights need no key, 401s carry CORS headers, and an unauthenticated body is
    # never read. It also covers the /mcp mount below.
    app.add_middleware(
        AuthMiddleware, authenticator=authenticator, enforce=cfg.auth.enforce,
        session_authenticator=session_authenticator,
        cookie_name=session_authenticator.cookie_name_now if session_authenticator else None,
        proxy_names=cfg.server.allowed_hosts, admin_authenticator=admin_authenticator,
        limiter=BadKeyLimiter())

    # Per-session state: mode + hint rotation cursor
    _session_state: dict[str, dict] = {}  # session_id -> {"mode": str, "cursor": int}

    from fastapi.middleware.cors import CORSMiddleware
    _port = cfg.server.port  # use the configured port, not a hardcoded default
    # With authentication on, only the Obsidian plugin, this server's own names and what the
    # operator listed; the usual dev-server ports stay open only while it is off.
    _origins = [
        "app://obsidian.md",
        "http://localhost", f"http://localhost:{_port}",
        "http://127.0.0.1", f"http://127.0.0.1:{_port}",
    ]
    if not cfg.auth.enforce:
        _origins += ["http://localhost:3000", "http://localhost:5173",
                     "http://127.0.0.1:3000", "http://127.0.0.1:5173"]
    _origins += [o for o in cfg.server.cors_origins if o not in _origins]
    # Outside authentication, inside CORS: applies with enforcement off too, and a refused
    # request never reaches a key check or a route.
    app.add_middleware(RequestGuard, allowed_origins=_origins,
                       allowed_hosts=_answering_names(wiki_root, bind_host),
                       proxy_names=cfg.server.allowed_hosts,
                       # The admin listener answers only to this machine's names, whatever the
                       # public bind is, unless the operator bound it elsewhere on purpose.
                       admin_hosts=_answering_names(wiki_root, cfg.server.admin_host))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )
    # Outermost: a refusal from any layer below carries the headers too.
    app.add_middleware(SecurityHeadersMiddleware)

    from synthadoc.auth.throttle import SignInThrottle
    from synthadoc.integration.auth_routes import register_auth_routes
    async def _audit_event(event: str, metadata: dict, actor: Optional[str]) -> None:
        """An auth event for the wiki audit log. Callers treat a failure as a skipped row."""
        await app.state.orch._audit.write_event(event, metadata=metadata, actor=actor)

    register_auth_routes(app, enforce=cfg.auth.enforce, session_auth=session_authenticator,
                         throttle=SignInThrottle(), password_rules=cfg.auth.password_rules,
                         proxy_names=cfg.server.allowed_hosts,
                         allow_plain_http=cfg.server.allow_plain_http, audit=_audit_event)

    if enable_mcp:
        from synthadoc.integration.mcp_server import create_mcp_server
        _mcp = create_mcp_server(orchestrator=orch)
        app.mount("/mcp", _mcp.sse_app())

    @app.get("/", response_class=Response)
    async def index():
        from synthadoc.cli.logo import banner_text
        import synthadoc
        text = banner_text(version=synthadoc.__version__)
        text += (
            f"  Endpoints\n"
            f"  ---------------------------------\n"
            f"  GET  /health          liveness probe\n"
            f"  GET  /status          wiki stats\n"
            f"  POST /analyse         analyse source without writing pages\n"
            f"  POST /jobs/ingest     enqueue ingest job\n"
            f"  POST /jobs/lint       enqueue lint job\n"
            f"  GET  /jobs            list jobs\n"
            f"  GET  /jobs/{{id}}       job detail\n"
            f"  POST /query           query the wiki\n"
            f"  GET  /lint/report     orphans + contradictions\n"
        )
        return Response(content=text, media_type="text/plain; charset=utf-8")

    def _secret_storage_usable() -> bool:
        """With sign-in on, can the server still reach the folder that holds users and keys?
        A container whose ``/state`` belongs to another user answers every request with 401 and
        would otherwise look healthy. Read-only checks plus the idempotent folder check; no path
        or hint leaves the process."""
        from synthadoc.security import paths
        try:
            wiki_id = paths.read_wiki_id(wiki_root)
            if wiki_id:
                paths.secret_dir("auth", wiki_id, wiki_root=wiki_root)
            return True
        except (paths.SecretPathError, OSError):
            return False

    @app.get("/health")
    async def health(request: Request, challenge: str | None = None):
        body = {"status": "ok"}
        if cfg.auth.enforce and not _secret_storage_usable():
            body = {"status": "degraded", "reason": "sign-in secret storage is unusable"}
        elif cfg.auth.enforce and admin_authenticator is not None and not admin_authenticator.has_key:
            # Storage works now (or the key was never made): the admin listener starts only with
            # the server, so the local CLI cannot sign in until it is restarted.
            body = {"status": "degraded",
                    "reason": "the local admin key is not loaded; restart the server"}
        # Only the admin listener, and only for a well-formed challenge: it shows the CLI
        # that this server holds the admin key (an HMAC; the key is never sent).
        if (challenge is not None and admin_authenticator is not None
                and (request.scope.get("state") or {}).get("listener") == "admin"):
            answer = admin_authenticator.prove(challenge)
            if answer is not None:
                body["proof"] = answer
        return body

    def _peer_gate(request: Request) -> None:
        """A sensitive wiki answers cross-wiki calls only to the peer key of an allowlisted
        coordinator. Everything else gets the generic refusal; the reason is logged, never
        sent. With enforcement off nobody can be identified, so everything is refused."""
        if not cfg.auth.sensitive:
            return
        reason = None
        principal = principal_of(request.scope)
        if not cfg.auth.enforce:
            reason = "enforcement is off"
        elif principal is None or principal.type != "api_key":
            reason = "the caller is not a peer key"
        elif peers.coordinator_of(principal.name) not in cfg.auth.cross_wiki_allow:
            reason = "the coordinator is not allowed"
        if reason is not None:
            logger.warning("sensitive wiki: refused a cross-wiki request (%s)", reason)
            raise HTTPException(status_code=403, detail="Not permitted")

    @app.get("/epoch")
    async def epoch_endpoint(request: Request):
        """Return this wiki's current content epoch. Used by peer wikis to build cross-wiki cache keys."""
        _peer_gate(request)
        return {"epoch": app.state.orch._wiki_epoch, "wiki_name": wiki_root.name}

    @app.post("/shutdown")
    async def shutdown():
        """Gracefully stop this wiki server. Used by `synthadoc stop`."""
        import asyncio as _asyncio
        async def _stop():
            await _asyncio.sleep(0.1)
            _request_server_stop(app.state)
        _asyncio.create_task(_stop())
        return {"status": "stopping"}

    def _may(request: Request, scope: str) -> bool:
        """No principal means the request did not pass the middleware: refuse."""
        principal = principal_of(request.scope)
        return principal is not None and principal.has_scope(scope)

    def _visible(request: Request, value):
        """Server paths are for admins (and the local principal) only."""
        return value if _may(request, "admin") else hide_server_paths(value, wiki_root)

    @app.get("/status")
    async def status(request: Request):
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
        orch = app.state.orch
        principal = principal_of(request.scope)
        jobs = await orch.queue.list_jobs()
        jobs = visible_jobs(jobs, submitter=principal.subject, scopes=principal.scopes)
        pending = sum(1 for j in jobs if j.status == JobStatus.PENDING)
        pages = [s for s in orch._store.list_pages() if s not in LINT_SKIP_SLUGS]
        return {
            "wiki": (str(wiki_root) if _may(request, "admin")
                     else resolve_display_name(orch._cfg, wiki_root)),
            "pages": len(pages),
            "jobs_pending": pending,
            "jobs_total": len(jobs),
            "product": "Synthadoc",
            "version": synthadoc.__version__,
        }

    @app.get("/registry")
    async def registry_endpoint():
        """Return all registered wikis with their port and running state."""
        from synthadoc.cli._local import wiki_uses_tls
        from synthadoc.cli._wiki import read_registry_all, probe_port
        reg = read_registry_all()
        result = {}
        for name, entry in reg.items():
            port = entry.get("port")
            tls = wiki_uses_tls(Path(entry["path"])) if entry.get("path") else None
            result[name] = {"port": port, "running": probe_port(port, tls=tls) if port else False}
        return JSONResponse(content={"wikis": result}, headers=_NO_STORE)

    @app.get("/config")
    async def config_info():
        return {
            "domain": cfg.wiki.domain,
            "check_url_availability": cfg.lint.check_url_availability,
        }

    def _query_rights(request: Request) -> dict:
        """What the query agent may do for this caller.

        ``principal_of`` returning None means the request bypassed AuthMiddleware
        entirely (its own docstring: treat that as deny, never as a silent local
        caller) — AuthMiddleware is always installed and sets ``principal=LOCAL``
        whenever ``[auth] enforce`` is off, so a normal request, enforcement on or
        off, always has a principal here. Raising keeps a real owner string flowing
        to orchestrator.query()/query_stream() and everything built on it (step 8's
        job submitter), instead of a `None` that would silently record an untracked job.
        """
        principal = principal_of(request.scope)
        if principal is None:
            raise HTTPException(status_code=403, detail="Authentication required")
        return {"scopes": principal.scopes, "show_server_paths": principal.has_scope("admin"),
                "owner": principal.subject}

    def _offered(hints: list[str], scopes: frozenset[str], mode: str, start: int = 0) -> list[str]:
        """The suggestions this caller may run (step 11). Chat refuses the rest anyway."""
        from synthadoc.agents.hint_scopes import visible_hints
        return visible_hints(hints, scopes, mode, start)

    def _caller_scopes(request: Request) -> frozenset[str]:
        principal = principal_of(request.scope)
        return principal.scopes if principal else frozenset()

    def _cache_model(model: str, rights: dict) -> str:
        """An answer that may name server paths, or was written for another role, must not be
        served from the cache to this caller."""
        if not rights["show_server_paths"]:
            model = f"{model}|no-paths"
        if "operate" not in rights["scopes"]:
            model += "|add-only" if "write" in rights["scopes"] else "|read-only"
        return model

    async def _run_query(question: str, rights: dict, timeout_seconds: int = 60) -> dict:
        try:
            result = await app.state.orch.query(question, timeout_seconds=timeout_seconds,
                                                **rights)
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=f"Query timed out after {timeout_seconds}s") from exc
        except Exception as exc:
            known = _classify_llm_error(exc)
            if known:
                logger.warning("LLM rate limit during query: %s", exc)
                raise known from exc
            if isinstance(exc, (EnvironmentError, OSError)) and "[ERR-PROV-" in str(exc):
                logger.warning("Provider not available: %s", exc)
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            logger.exception("Query failed")
            raise HTTPException(status_code=502, detail="LLM provider unavailable") from exc
        return {
            "answer": result.answer,
            "citations": result.citations,
            "knowledge_gap": result.knowledge_gap,
            "suggested_searches": result.suggested_searches,
            "cacheable": result.cacheable,
            "routing_warning": result.routing_warning,
        }

    _NO_STORE = {"Cache-Control": "no-store"}

    @app.get("/query")
    async def query(request: Request, q: str, timeout_seconds: int = 60,
                    no_cache: bool = False):
        if not q.strip():
            raise HTTPException(status_code=400, detail="q must not be empty")
        orch = app.state.orch
        from synthadoc.core.cache import make_query_cache_key
        _qcfg = orch._cfg.agents.resolve("query")
        _query_model = f"{_qcfg.provider}/{_qcfg.model}"
        rights = _query_rights(request)
        cache_key = make_query_cache_key(q, orch._wiki_epoch, _cache_model(_query_model, rights))
        if not no_cache:
            cached = await orch._cache.get_query(cache_key)
            if cached is not None:
                return JSONResponse(content=cached, headers=_NO_STORE)
        result = await _run_query(q, rights, timeout_seconds=timeout_seconds)
        if result.get("cacheable", True):
            await orch._cache.set_query(cache_key, orch._wiki_epoch, result)
        return JSONResponse(content=result, headers=_NO_STORE)

    @app.post("/query")
    async def query_post(req: QueryRequest, request: Request):
        orch = app.state.orch
        from synthadoc.core.cache import make_query_cache_key
        _qcfg = orch._cfg.agents.resolve("query")
        _query_model = f"{_qcfg.provider}/{_qcfg.model}"
        rights = _query_rights(request)
        cache_key = make_query_cache_key(req.question, orch._wiki_epoch,
                                         _cache_model(_query_model, rights))
        if not req.no_cache:
            cached = await orch._cache.get_query(cache_key)
            if cached is not None:
                return JSONResponse(content=cached, headers=_NO_STORE)
        result = await _run_query(req.question, rights, timeout_seconds=req.timeout_seconds)
        if result.get("cacheable", True):
            await orch._cache.set_query(cache_key, orch._wiki_epoch, result)
        return JSONResponse(content=result, headers=_NO_STORE)

    @app.post("/retrieve")
    async def retrieve(req: RetrieveRequest, request: Request):
        """Retrieval only (BM25, fused with embeddings when enabled) — no LLM, no
        synthesis. Used by cross-wiki coordinators.

        Pages are returned best first; ``score`` is the BM25 score (0 for a page
        only the embedding search found), so coordinators merge by position.
        """
        _peer_gate(request)
        if not req.question.strip():
            raise HTTPException(status_code=400, detail="question must not be empty")
        result = await retrieve_pages(app.state.orch, req.question, req.sub_questions, req.top_k)
        return JSONResponse(content=result, headers=_NO_STORE)

    @app.post("/cross-wiki/query")
    async def cross_wiki_query(req: CrossWikiQueryRequest, request: Request):
        if not req.question.strip():
            raise HTTPException(status_code=400, detail="question must not be empty")
        agent = _make_cross_wiki_agent(app, _caller_scopes(request))
        result = await agent.run(req.question, history=req.history or None)
        return JSONResponse(content={
            "answer": result.answer,
            "citations": result.citations,
            "knowledge_gap": result.knowledge_gap,
            "suggested_searches": result.suggested_searches,
            "tokens_used": result.tokens_used,
            "routing_warning": result.routing_warning,
            "cross_wiki_searched": result.cross_wiki_searched,
            "cross_wiki_offline": result.cross_wiki_offline,
            "cross_wiki_unlinked": result.cross_wiki_unlinked,
            "cross_wiki_skipped": result.cross_wiki_skipped,
            "cross_wiki_skip_reason": result.cross_wiki_skip_reason,
        }, headers=_NO_STORE)

    @app.get("/cross-wiki/query/stream")
    async def cross_wiki_query_stream(request: Request, q: str, session_id: str | None = None, timeout_seconds: int = 90, no_cache: bool = False):
        import asyncio as _asyncio
        import json as _json
        from fastapi.responses import StreamingResponse
        from synthadoc.cli._wiki import read_registry_all
        if not q.strip():
            raise HTTPException(status_code=400, detail="q must not be empty")

        _orch = app.state.orch
        if session_id:
            await authorize_session(_orch._audit, principal_of(request.scope), session_id,
                                    create_mode="POWER_USER")

        async def generate():
            # Load conversation history for multi-turn support
            _history: list[dict] = []
            if session_id:
                try:
                    _history = await _orch._audit.get_all_messages(session_id)
                except Exception:
                    pass

            registry = read_registry_all()
            # Only wikis that allow this one, and each peer's key (blocking: off the loop).
            registry = await _asyncio.to_thread(
                peers.eligible_peers, registry, _orch._root.name, _orch._root)
            _peer_hdrs = await _asyncio.to_thread(
                peers.peer_headers, _orch._root, registry, _orch._root.name,
                allow_plain_http=bool(getattr(_orch._cfg.server, "allow_plain_http", False)))
            _qcfg = _orch._cfg.agents.resolve("query")
            _cw_model = f"{_qcfg.provider}/{_qcfg.model}"

            # Always compute the cache key and check for a hit, even in multi-turn sessions.
            # A cached standalone answer is valid for the same question regardless of session
            # history — history only matters for genuine follow-ups, which have different
            # question text and thus a different key anyway.
            _peer_epochs = await _cw_fetch_peer_epochs(
                registry, _orch._root.name, _orch._wiki_epoch, headers=_peer_hdrs)
            _cache_key = _cw_cache_key(q, _peer_epochs, _cw_model)
            _cached = None if no_cache else await _cw_cache_read(_cache_key, _orch)
            if _cached is not None:
                _unlinked = _cached.get("cross_wiki_unlinked", [])
                _responded = [w for w in _cached.get("cross_wiki_searched", [])
                              if w not in _cached.get("cross_wiki_offline", []) and w not in _unlinked]
                yield f"event: wikis_querying\ndata: {_json.dumps({'wikis': _cached.get('cross_wiki_searched', [])})}\n\n"
                yield f"event: wikis_result\ndata: {_json.dumps({'responded': _responded, 'offline': _cached.get('cross_wiki_offline', []), 'unlinked': _unlinked})}\n\n"
                yield f"event: token\ndata: {_json.dumps({'text': _cached['answer']})}\n\n"
                if _cached.get("citations"):
                    yield f"event: citations\ndata: {_json.dumps({'citations': _cached['citations']})}\n\n"
                if _cached.get("knowledge_gap"):
                    _raw = _cached.get("suggested_searches", [])
                    _filtered = _filter_blocked_suggestions(_raw, load_blocked_domains(_orch._root))
                    yield f"event: gap\ndata: {_json.dumps({'gap': True, 'suggested_searches': _filtered})}\n\n"
                if session_id and _cached.get("answer"):
                    try:
                        await _orch._audit.append_message(session_id, "user", q)
                        await _orch._audit.append_message(
                            session_id, "assistant", _cached["answer"],
                            citations=_cached.get("citations") or None,
                            gap_suggestions=_cached.get("suggested_searches") or None,
                        )
                    except _asyncio.CancelledError:
                        return
                    except Exception as _ae:
                        logger.warning("cross-wiki audit save failed for session %s: %s", session_id, _ae)
                yield f"event: done\ndata: {_json.dumps({'knowledge_gap': _cached.get('knowledge_gap', False), 'cross_wiki_offline': _cached.get('cross_wiki_offline', []), 'cross_wiki_skipped': _cached.get('cross_wiki_skipped', False), 'cross_wiki_skip_reason': _cached.get('cross_wiki_skip_reason', ''), 'routing_warning': _cached.get('routing_warning', '')})}\n\n"
                return

            # Live query — pass history for genuine multi-turn follow-ups
            # Use a Future so _on_wikis_selected can fire wikis_querying with real
            # wiki names as soon as _wiki_pick resolves, before the gather fan-out.
            _wikis_future: _asyncio.Future = _asyncio.get_running_loop().create_future()

            def _on_wikis_selected(names: list[str]) -> None:
                if not _wikis_future.done():
                    _wikis_future.set_result(names)

            agent = _make_cross_wiki_agent(app, _caller_scopes(request))
            _agent_task = _asyncio.create_task(
                _asyncio.wait_for(
                    agent.run(q, history=_history or None, on_wikis_selected=_on_wikis_selected),
                    timeout=timeout_seconds,
                )
            )

            # Wait for wiki selection (fires before gather fan-out) or agent completion
            # (action-detected fast path sets [] and returns before wiki pick).
            _done, _ = await _asyncio.wait(
                {_agent_task, _asyncio.ensure_future(_wikis_future)},
                return_when=_asyncio.FIRST_COMPLETED,
            )
            _picked: list[str] = []
            if _wikis_future.done() and not _wikis_future.cancelled():
                try:
                    _picked = _wikis_future.result()
                except Exception:
                    pass
            yield f"event: wikis_querying\ndata: {_json.dumps({'wikis': _picked})}\n\n"

            if _agent_task not in _done:
                try:
                    result = await _agent_task
                except _asyncio.TimeoutError:
                    yield f"event: error\ndata: {_json.dumps({'message': f'Query timed out after {timeout_seconds}s'})}\n\n"
                    return
                except Exception as exc:
                    # Log the real exception server-side only — its message text
                    # can carry internal details (paths, hostnames, library
                    # internals) that must not reach the external client. #CodeQL py/stack-trace-exposure
                    logger.exception("cross-wiki query failed for session %s", session_id)
                    yield f"event: error\ndata: {_json.dumps({'message': 'The query could not be completed due to an internal error.'})}\n\n"
                    return
            else:
                try:
                    result = _agent_task.result()
                except _asyncio.TimeoutError:
                    yield f"event: error\ndata: {_json.dumps({'message': f'Query timed out after {timeout_seconds}s'})}\n\n"
                    return
                except Exception as exc:
                    logger.exception("cross-wiki query failed for session %s", session_id)
                    yield f"event: error\ndata: {_json.dumps({'message': 'The query could not be completed due to an internal error.'})}\n\n"
                    return

            yield f"event: wikis_result\ndata: {_json.dumps({'responded': [w for w in result.cross_wiki_searched if w not in result.cross_wiki_offline and w not in result.cross_wiki_unlinked], 'offline': result.cross_wiki_offline, 'unlinked': result.cross_wiki_unlinked})}\n\n"
            yield f"event: token\ndata: {_json.dumps({'text': result.answer})}\n\n"
            if result.citations:
                yield f"event: citations\ndata: {_json.dumps({'citations': result.citations})}\n\n"
            if result.knowledge_gap:
                _raw = result.suggested_searches or []
                _filtered = _filter_blocked_suggestions(_raw, load_blocked_domains(_orch._root))
                yield f"event: gap\ndata: {_json.dumps({'gap': True, 'suggested_searches': _filtered})}\n\n"
            # Persist before done so the client's sidebar refresh sees fresh data
            if session_id and result.answer:
                try:
                    await _orch._audit.append_message(session_id, "user", q)
                    await _orch._audit.append_message(
                        session_id, "assistant", result.answer,
                        citations=result.citations or None,
                        gap_suggestions=result.suggested_searches or None,
                    )
                except _asyncio.CancelledError:
                    return
                except Exception as _ae:
                    logger.warning("cross-wiki audit save failed for session %s: %s", session_id, _ae)
            # Cache write — only for first-turn queries (no prior history) to avoid caching
            # context-dependent follow-up answers that are only valid within that conversation.
            if result.cacheable and result.answer and not _history:
                await _cw_cache_write(_cache_key, _orch, result)
            yield f"event: done\ndata: {_json.dumps({'knowledge_gap': result.knowledge_gap, 'cross_wiki_offline': result.cross_wiki_offline, 'cross_wiki_skipped': result.cross_wiki_skipped, 'cross_wiki_skip_reason': result.cross_wiki_skip_reason, 'routing_warning': result.routing_warning})}\n\n"

        return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/query/stream")
    async def query_stream(request: Request, q: str, session_id: str | None = None,
                           no_cache: bool = False, timeout_seconds: int = 60):
        import asyncio as _asyncio
        import json as _json
        from fastapi.responses import StreamingResponse
        if not q.strip():
            raise HTTPException(status_code=400, detail="q must not be empty")
        orch = app.state.orch
        _audit = orch._audit
        _chat_cfg = cfg.chat  # ChatConfig instance
        rights = _query_rights(request)
        if session_id:
            await authorize_session(_audit, principal_of(request.scope), session_id,
                                    create_mode="POWER_USER")

        _sstate = _session_state.get(session_id or "", {"mode": "POWER_USER", "cursor": 0})
        session_mode: str = _sstate["mode"]

        # Load conversation history and detect overflow in a single guard block
        _history: list[dict] = []
        _summary_notice: str | None = None
        if session_id and _chat_cfg.conversation_history_turns > 0:
            from synthadoc.agents.summarize_agent import SummarizeAgent as _SummarizeAgent
            from synthadoc.providers import make_provider as _make_provider
            turns = _chat_cfg.conversation_history_turns
            try:
                _all_messages = await _audit.get_all_messages(session_id)
                _history = _all_messages[-(turns * 2):]
                _existing_summary, _summary_turn_count = await _audit.get_summary(session_id)
                _total_turns = len(_all_messages) // 2  # rough: pairs of user/assistant
                _overflow_turns = _total_turns - turns
                if _overflow_turns > 0 and _overflow_turns > _summary_turn_count:
                    # New overflow since last summary — compress
                    _overflow_msgs = _all_messages[: len(_all_messages) - turns * 2]
                    try:
                        _provider = _make_provider("query", cfg)
                        _new_summary = await _SummarizeAgent(_provider).run(_overflow_msgs)
                        if _new_summary:
                            await _audit.update_summary(session_id, _new_summary, _overflow_turns)
                            if not _existing_summary:
                                _summary_notice = _HISTORY_OVERFLOW_NOTICE
                            logger.info(
                                "Session %s: history compressed (%d turns → summary).",
                                session_id, _total_turns
                            )
                    except Exception as _se:
                        logger.warning("SummarizeAgent failed for session %s: %s", session_id, _se)
            except Exception as _oe:
                logger.warning("Overflow check failed for session %s: %s", session_id, _oe)
                _history = []

        # Actions and repeat intents must never be served from cache — they run live
        # operations whose result depends on current wiki state and session context.
        from synthadoc.agents.action_agent import _ACTION_RE as _ARE, _REPEAT_RE as _RRE
        _looks_like_action = bool(_ARE.search(q) or (_RRE.search(q) and _history))
        if not no_cache and not _looks_like_action:
            from synthadoc.core.cache import make_query_cache_key
            _qcfg = orch._cfg.agents.resolve("query")
            _query_model = f"{_qcfg.provider}/{_qcfg.model}"
            cache_key = make_query_cache_key(q, orch._wiki_epoch,
                                                 _cache_model(_query_model, rights))
            cached = await orch._cache.get_query(cache_key)
            if cached is not None:
                async def _cached_stream():
                    if _summary_notice:
                        yield f"event: notice\ndata: {_json.dumps({'text': _summary_notice})}\n\n"
                    events = [
                        {"event": "status", "data": {"phase": "synthesizing", "sources": len(cached.get("citations", []))}},
                    ]
                    for word in cached["answer"].split(" "):
                        events.append({"event": "token", "data": {"text": word + " "}})
                    events.append({"event": "citations", "data": {"citations": cached.get("citations", [])}})
                    if cached.get("knowledge_gap") and cached.get("suggested_searches"):
                        _filtered_cached = _filter_blocked_suggestions(
                            cached["suggested_searches"], load_blocked_domains(orch._root))
                        if _filtered_cached:
                            events.append({"event": "gap", "data": {"suggested_searches": _filtered_cached}})
                    from synthadoc.agents.hint_engine import HintEngine
                    _ss = _session_state.get(session_id or "", {})
                    cursor = _ss.get("cursor", 0)
                    prev_hints = _ss.get("last_hints", [])
                    next_hints, new_cursor = HintEngine.after_response_windowed(
                        cached.get("answer", ""), session_mode, cursor,
                        question=q,
                        previous_hints=prev_hints,
                    )
                    if session_id and session_id in _session_state:
                        _session_state[session_id]["cursor"] = new_cursor
                        _session_state[session_id]["last_hints"] = next_hints
                    # Persist before done so the client's sidebar refresh sees fresh data
                    try:
                        if session_id:
                            await orch._audit.append_message(session_id, "user", q)
                            await orch._audit.append_message(
                                session_id, "assistant", cached.get("answer", ""),
                                citations=cached.get("citations") or None,
                                gap_suggestions=cached.get("suggested_searches") or None,
                            )
                    except _asyncio.CancelledError:
                        return  # server shutdown or client disconnect — stop cleanly
                    events.append({"event": "done", "data": {
                        "next_hints": _offered(next_hints, rights["scopes"], session_mode, new_cursor)}})
                    for evt in events:
                        yield f"event: {evt['event']}\ndata: {_json.dumps(evt['data'])}\n\n"
                return StreamingResponse(_cached_stream(), media_type="text/event-stream")

        async def _live_stream():
            nonlocal _summary_notice
            full_answer = ""
            citations = []
            _is_cacheable = True
            _knowledge_gap = False
            _suggested_searches: list[str] = []
            try:
                # Use timeout_at (rather than timeout) so we can reschedule the
                # deadline when a confirm_request gate opens.  The user's diff-
                # reading time should not count against the LLM computation budget.
                _loop = _asyncio.get_running_loop()
                _ot_deadline = (_loop.time() + timeout_seconds) if timeout_seconds > 0 else None
                async with _asyncio.timeout_at(_ot_deadline) as _outer_to:
                    async for evt in orch.query_stream(q, session_id=session_id,
                                                       session_mode=session_mode,
                                                       history=_history,
                                                       timeout_seconds=timeout_seconds,
                                                       **rights):
                        # Change 4: emit notice SSE before first token/clarify
                        if _summary_notice:
                            yield f"event: notice\ndata: {_json.dumps({'text': _summary_notice})}\n\n"
                            _summary_notice = None

                        # When a confirm_request gate opens, extend the outer
                        # deadline by the gate's own timeout so the user's diff-
                        # reading time doesn't count against the LLM computation
                        # budget.  Only reschedule when the payload carries an
                        # explicit timeout_seconds — avoids hardcoding a fallback
                        # that would drift from the value in tool_confirm.
                        if evt["event"] in ("confirm_request", "scoped_edit_confirm") and _outer_to.when() is not None:
                            _gate_secs = evt["data"].get("timeout_seconds")
                            if _gate_secs is not None:
                                _new_deadline = _loop.time() + int(_gate_secs) + 10  # +10 s buffer
                                if _new_deadline > _outer_to.when():
                                    _outer_to.reschedule(_new_deadline)

                        if evt["event"] == "clarify":
                            if session_id:
                                from synthadoc.agents.action_agent import CLARIFY_STORE_PREFIX
                                await orch._audit.append_message(session_id, "user", q)
                                clarify_text = evt["data"].get("prompt", "")
                                cands = evt["data"].get("candidates", [])
                                if cands:
                                    clarify_text += "\n" + "\n".join(
                                        f"{i+1}. {c}" for i, c in enumerate(cands)
                                    )
                                await orch._audit.append_message(
                                    session_id, "assistant",
                                    CLARIFY_STORE_PREFIX + clarify_text,
                                )
                            yield f"event: clarify\ndata: {_json.dumps(evt['data'])}\n\n"
                            continue
                        elif evt["event"] == "token":
                            full_answer += evt["data"].get("text", "")
                        elif evt["event"] == "answer":
                            # Final text with citation links resolved; replaces the tokens.
                            full_answer = evt["data"].get("text", full_answer)
                        elif evt["event"] == "citations":
                            citations = evt["data"].get("citations", [])
                        elif evt["event"] == "gap":
                            _knowledge_gap = True
                            _raw = evt["data"].get("suggested_searches", [])
                            _suggested_searches = _filter_blocked_suggestions(
                                _raw, load_blocked_domains(orch._root))
                            evt["data"]["suggested_searches"] = _suggested_searches
                        elif evt["event"] == "done":
                            _is_cacheable = evt["data"].get("cacheable", True)
                            from synthadoc.agents.hint_engine import HintEngine
                            _ss = _session_state.get(session_id or "", {})
                            cursor = _ss.get("cursor", 0)
                            prev_hints = _ss.get("last_hints", [])
                            next_hints, new_cursor = HintEngine.after_response_windowed(
                                full_answer, session_mode, cursor,
                                question=q,
                                previous_hints=prev_hints,
                            )
                            # An action brings its own (run it again, token limit).
                            next_hints = evt["data"].get("next_hints") or next_hints
                            if session_id and session_id in _session_state:
                                _session_state[session_id]["cursor"] = new_cursor
                                _session_state[session_id]["last_hints"] = next_hints
                            # Persist before yielding done so the client's sidebar refresh sees fresh data
                            if session_id and full_answer:
                                await orch._audit.append_message(session_id, "user", q)
                                await orch._audit.append_message(
                                    session_id, "assistant", full_answer,
                                    citations=citations or None,
                                    gap_suggestions=_suggested_searches if _knowledge_gap else None,
                                )
                            done_payload = {**evt["data"], "next_hints": _offered(
                                next_hints, rights["scopes"], session_mode, new_cursor)}
                            # Always a maintenance step, and every workflow needs operate.
                            if "operate" not in rights["scopes"]:
                                done_payload.pop("pre_prompt", None)
                            yield f"event: done\ndata: {_json.dumps(done_payload)}\n\n"
                            continue
                        yield f"event: {evt['event']}\ndata: {_json.dumps(evt['data'])}\n\n"
            except _asyncio.CancelledError:
                return  # server shutdown or client disconnect — stop cleanly
            except TimeoutError:
                yield f"event: error\ndata: {_json.dumps({'message': f'Query timed out after {timeout_seconds}s.'})}\n\n"
                return
            except Exception as exc:
                known = _classify_llm_error(exc)
                if not known:
                    logger.exception("Streaming query failed")
                msg = known.detail if known else "LLM provider unavailable"
                yield f"event: error\ndata: {_json.dumps({'message': msg})}\n\n"
                return
            # Strip [GAP] sentinel the LLM may have prepended (guard B, streaming path)
            if full_answer.startswith("[GAP]"):
                full_answer = full_answer[len("[GAP]"):].lstrip("\n")
            if full_answer and _is_cacheable:
                from synthadoc.core.cache import make_query_cache_key
                _qcfg = orch._cfg.agents.resolve("query")
                _query_model = f"{_qcfg.provider}/{_qcfg.model}"
                cache_key = make_query_cache_key(q, orch._wiki_epoch,
                                                 _cache_model(_query_model, rights))
                await orch._cache.set_query(cache_key, orch._wiki_epoch, {
                    "answer": full_answer, "citations": citations,
                    "knowledge_gap": _knowledge_gap,
                    "suggested_searches": _suggested_searches,
                })

        return StreamingResponse(_live_stream(), media_type="text/event-stream")

    @app.post("/sessions")
    async def create_session(request: Request):
        import uuid as _uuid
        orch = app.state.orch
        session_id = str(_uuid.uuid4())
        page_count = len(orch._store.list_pages())
        summary: dict = {}
        if page_count < 5:
            mode = "NEW_WIKI"
        elif not await orch._audit.has_prior_sessions():
            mode = "EXPLORER"
        else:
            summary = await orch._audit.get_lifecycle_summary()
            _db_health = summary.get("stale", 0) + summary.get("contradicted", 0)
            if _db_health > 0:
                # HEALTH_CHECK already determined by stale/contradicted — use the
                # fast frontmatter scan so we don't read every page's content.
                summary["orphan"] = orch._store.count_orphan_active_pages()
            else:
                # DB looks healthy — do a live orphan graph check so newly ingested
                # pages (not yet linted, no orphan: true in frontmatter) are counted.
                # App.tsx fetches GET /lifecycle/status separately for the text
                # pre-prompt; this drives the initial hint chip priority.
                from synthadoc.agents.lint_agent import find_orphan_slugs as _sess_find_orphans
                from synthadoc.storage.wiki import LifecycleState as _SLS
                _sess_active: dict[str, str] = {}
                _sess_all: dict[str, str] = {}
                for _slug in orch._store.list_pages():
                    _p = orch._store.read_page(_slug)
                    if _p and _p.content:
                        _st = _p.status
                        if _st == _SLS.ACTIVE:
                            _sess_active[_slug] = _p.content
                            _sess_all[_slug] = _p.content
                        elif _st == _SLS.CONTRADICTED:
                            _sess_all[_slug] = _p.content
                summary["orphan"] = len(_sess_find_orphans(_sess_active, link_texts=_sess_all))
            summary["content_health"] = orch._store.count_content_health_issues(exclude_types=REPORT_ONLY_ISSUE_TYPES)
            has_health_issues = (
                summary.get("stale", 0)
                + summary.get("contradicted", 0)
                + summary.get("orphan", 0)
                + summary.get("content_health", 0) > 0
            )
            mode = "HEALTH_CHECK" if has_health_issues else "POWER_USER"
        _creator = principal_of(request.scope)
        if _creator is None:
            raise HTTPException(status_code=403, detail="Forbidden")
        await orch._audit.create_session(session_id, mode, _creator.subject)
        from synthadoc.agents.hint_engine import HintEngine
        _session_state[session_id] = {"mode": mode, "cursor": 0, "last_hints": []}
        return {
            "session_id": session_id,
            "mode": mode,
            "initial_hints": _offered(HintEngine.initial_hints(mode, context=summary),
                                      _creator.scopes, mode),
            "wiki_name": wiki_root.name,
            "display_name": resolve_display_name(orch._cfg, wiki_root),
        }

    @app.get("/sessions")
    async def list_sessions(request: Request, limit: int = 20):
        from fastapi.responses import JSONResponse
        principal = principal_of(request.scope)
        if principal is None:
            raise HTTPException(status_code=403, detail="Forbidden")
        data = await app.state.orch._audit.list_sessions(
            limit=limit, owner=principal.subject, include_all=principal.has_scope("admin"))
        data = mask_session_rows(data, principal)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})

    @app.get("/sessions/{session_id}/messages")
    async def get_session_messages(request: Request, session_id: str):
        audit = app.state.orch._audit
        principal = principal_of(request.scope)
        await authorize_session(audit, principal, session_id, admin_read=True)
        messages = await audit.get_all_messages(session_id)
        _, owner = await audit.get_session_owner(session_id)
        if principal.type != "local" and owner != principal.subject:
            audit_admin_read(principal, session_id)
            try:
                await _audit_event("session_admin_read",
                                   {"session_id": session_id, "owner": owner}, principal.subject)
            except Exception as exc:                  # noqa: BLE001 - a missing row never blocks the read
                logger.warning("could not record the admin read of a session: %s", exc)
            return mask_messages(messages)
        return messages

    @app.get("/hints")
    async def get_hints(request: Request, mode: str = "POWER_USER"):
        from synthadoc.agents.hint_engine import HintEngine
        return {"hints": _offered(HintEngine.initial_hints(mode), _caller_scopes(request), mode)}

    @app.get("/graph")
    async def get_graph(view: Optional[str] = None, cluster: Optional[int] = None):
        """The knowledge graph. Default: every page and link.

        ``view=clusters`` returns one entry per cluster and the links between
        clusters (for large wikis); ``cluster=N`` returns that cluster's pages
        and their strongest links. See synthadoc.core.graph_views.
        """
        global _graph_task
        orch = app.state.orch
        graph_data = await orch._audit.read_graph()
        if graph_data is None:
            if _graph_task is None or _graph_task.done():
                _graph_task = asyncio.create_task(_background_build_graph())
                logger.info("[graph] computation started (lazy hydration)")
            return JSONResponse(content={"status": "computing"}, headers=_NO_STORE)
        # Reads every page's frontmatter: off the event loop, so other requests
        # are not held up on large wikis.
        enriched_nodes, valid_edges = await asyncio.to_thread(enrich_graph, orch._store, graph_data)
        clusters = len({n["cluster_id"] for n in enriched_nodes})
        summary = {
            "status": "ready",
            "node_count": len(enriched_nodes),
            "edge_count": len(valid_edges),
            "cluster_count": clusters,
        }
        if view == "clusters":
            return JSONResponse(content={**summary, **cluster_overview(enriched_nodes, valid_edges)},
                                headers=_NO_STORE)
        if cluster is not None:
            return JSONResponse(content={**summary, "cluster_id": cluster,
                                         **cluster_detail(enriched_nodes, valid_edges, cluster)},
                                headers=_NO_STORE)
        return JSONResponse(content={**summary, "nodes": enriched_nodes, "edges": valid_edges},
                            headers=_NO_STORE)

    async def _background_build_graph():
        try:
            from synthadoc.agents.lint_agent import LintAgent
            from synthadoc.providers import make_provider as _make_provider
            _orch = app.state.orch
            lint = LintAgent(
                provider=_make_provider("lint", _orch._cfg),
                store=_orch._store,
                log_writer=_orch._log,
                audit_db=_orch._audit,
                cfg=_orch._cfg,
            )
            nodes, edges = lint._build_graph()
            await _orch._audit.write_graph(nodes, edges)
            logger.info(
                "[graph] complete — %d nodes, %d edges, %d clusters",
                len(nodes), len(edges),
                len({n["cluster_id"] for n in nodes}) if nodes else 0,
            )
        except Exception as exc:
            logger.error("[graph] build failed: %s", exc)

    @app.post("/analyse")
    async def analyse_source(req: AnalyseRequest):
        """Run analysis pass on a source and return structured result without writing pages."""
        from synthadoc.agents.ingest_agent import IngestAgent
        from synthadoc.providers import make_provider
        from synthadoc.agents.skill_agent import SkillAgent, SkillNotFoundError
        orch = app.state.orch
        agent = IngestAgent(
            provider=make_provider("ingest", orch._cfg),
            store=orch._store, search=orch._search,
            log_writer=orch._log, audit_db=orch._audit,
            cache=orch._cache, max_pages=orch._cfg.ingest.max_pages_per_ingest,
            wiki_root=orch._root,
            cache_version=orch._cfg.cache.version,
            fetch_timeout=orch._cfg.ingest.fetch_timeout_seconds,
        )
        # URL sources go through the SSRF guard with the freshly loaded config, so
        # allow_private_urls matches what `ingest` does and hot-reloads like other settings.
        from synthadoc.core.url_policy import url_policy_from_config
        from synthadoc.security.ssrf import ResponseTooLarge, SsrfBlocked, make_fetcher
        runtime_cfg = orch.runtime_config()
        skill = SkillAgent(skill_kwargs={"url": {
            "fetch_timeout": runtime_cfg.ingest.fetch_timeout_seconds,
            # May resolve registry host names (blocking), so keep it off the event loop.
            "fetcher": make_fetcher(await asyncio.to_thread(url_policy_from_config, runtime_cfg)),
        }})
        # Security: restrict local file sources to within the wiki root so this
        # endpoint cannot be used to read arbitrary server files. Mirrors the
        # containment enforced by /ingest and IngestAgent, including the
        # server-side [server] allow_external_paths opt-in (never a request
        # flag), so `ingest <file> --analyse-only` accepts exactly the files that
        # `ingest <file>` accepts. URL and search-query sources are routed to
        # their skills unchanged.
        source_arg = req.source
        if skill.needs_path_resolution(req.source):
            p = Path(req.source)
            if not p.is_absolute():
                p = wiki_root / p
            # os.path.realpath + string-prefix check, not resolve()+relative_to() —
            # the latter isn't on CodeQL's py/path-injection recognized-sanitizer
            # list for this query. See 3347c5d for the /ingest endpoint fix using
            # the same idiom.
            real_p = os.path.realpath(str(p))
            real_root = os.path.realpath(str(wiki_root))
            inside_root = real_p == real_root or real_p.startswith(real_root + os.sep)
            if not inside_root and not orch._cfg.server.allow_external_paths:
                raise HTTPException(status_code=403, detail="source is outside wiki root")
            if is_protected_source(Path(real_p), wiki_root):
                raise HTTPException(status_code=403, detail=PROTECTED_REFUSAL)
            source_arg = real_p
        from synthadoc.errors import (SiteRateLimited, TlsConnectionError,
                                      TranscriptUnavailableError)
        try:
            extracted = await skill.extract(source_arg)
        except SiteRateLimited as exc:
            wait = str(int(exc.retry_after or 60))
            raise HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": wait})
        except TlsConnectionError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        except TranscriptUnavailableError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except SkillNotFoundError:
            raise HTTPException(
                status_code=422,
                detail="No matching source type for the given input. Provide a URL, file path, or search query.",
            )
        except SsrfBlocked as exc:
            raise HTTPException(status_code=403, detail=exc.public_message)
        except ResponseTooLarge as exc:
            raise HTTPException(status_code=413, detail=exc.public_message)
        text = extracted.text[:8000]
        analysis = await agent._analyse(text, bust_cache=False)
        analysis.pop("_tokens", None)
        return {"source": req.source, "analysis": analysis}

    @app.post("/jobs/ingest")
    async def enqueue_ingest(request: Request, req: IngestRequest):
        from synthadoc.core.schedule_dispatch import build_ingest_payload
        # --force skips the duplicate check and publishes directly, so it takes the same
        # scope as promoting a staged page.
        if req.force and not principal_of(request.scope).has_scope("operate"):
            raise HTTPException(status_code=403, detail=FORCE_NEEDS_OPERATE)
        if req.refresh and req.force:
            raise HTTPException(status_code=400, detail="Use refresh or force, not both")
        if req.refresh and not req.source.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="refresh takes a URL source")
        payload = build_ingest_payload(req.source, wiki_root, force=req.force,
                                       max_results=req.max_results,
                                       max_source_chars=req.max_source_chars)
        if req.refresh:
            payload["refresh"] = True
        try:
            job_id = await app.state.orch.queue.enqueue(
                "ingest", payload, submitter=principal_of(request.scope).subject)
        except QueueFull:
            raise HTTPException(status_code=429, detail="Queue is full — retry later")
        # Also checked when the job runs (it is not a duplicate): this tells the person who typed it.
        warnings = source_url_warnings(req.source)
        return {"job_id": job_id, "warnings": warnings} if warnings else {"job_id": job_id}

    @app.post("/jobs/lint")
    async def enqueue_lint(request: Request, req: LintRequest):
        from synthadoc.core.schedule_dispatch import build_lint_payload
        payload = build_lint_payload(req.scope, auto_resolve=req.auto_resolve,
                                     adversarial=req.adversarial, lifecycle=req.lifecycle,
                                     check_url_availability=req.check_url_availability)
        try:
            job_id = await app.state.orch.queue.enqueue(
                "lint", payload, submitter=principal_of(request.scope).subject)
        except QueueFull:
            raise HTTPException(status_code=429, detail="Queue is full — retry later")
        return {"job_id": job_id}

    @app.post("/ingest")
    async def agent_ingest(request: Request, req: AgentIngestRequest):
        # Validate path is within wiki_root before any filesystem access,
        # using os.path.realpath + a string-prefix check — the canonical
        # path-injection sanitizer idiom. Two Path-based variants
        # (resolve()+relative_to(), is_relative_to()) were tried first and
        # both still got flagged by CodeQL's py/path-injection query.
        real_src = os.path.realpath(req.source_path)
        real_root = os.path.realpath(str(wiki_root))
        if real_src != real_root and not real_src.startswith(real_root + os.sep):
            raise HTTPException(status_code=403, detail="source_path is outside wiki root")
        src = Path(real_src)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"File not found: {req.source_path}")
        try:
            job_id = await app.state.orch.queue.enqueue(
                "ingest", {"source": str(src)}, submitter=principal_of(request.scope).subject)
        except QueueFull:
            raise HTTPException(status_code=429, detail="Queue is full — retry later")
        return {"job_id": job_id}

    def _may_confirm(request: Request, run_id: str) -> bool:
        owners = app.state.confirm_owner_registry
        return may_confirm(principal_of(request.scope), owners.get(run_id), known=run_id in owners)

    @app.post("/action/confirm")
    async def action_confirm(request: Request, req: ActionConfirmRequest):
        gate = app.state.confirm_registry.get(req.run_id)
        if gate is not None and not _may_confirm(request, req.run_id):
            gate = None  # someone else's run looks like an unknown one
        if gate is None:
            raise HTTPException(status_code=404, detail="No pending confirmation for this run")
        if gate.is_set():
            raise HTTPException(status_code=409, detail="Confirmation already processed")
        app.state.confirm_result_registry[req.run_id] = req.confirmed
        gate.set()
        return {"ok": True}

    @app.post("/action/confirm-scoped")
    async def action_confirm_scoped(request: Request, req: ScopedConfirmRequest):
        gate = app.state.confirm_registry.get(req.run_id)
        if gate is not None and not _may_confirm(request, req.run_id):
            gate = None
        if gate is None or gate.is_set():
            raise HTTPException(status_code=404, detail="No pending scoped confirmation")
        app.state.confirm_result_registry[req.run_id] = {
            "confirmed": req.confirmed,
            "mode": req.mode,
            "included_block_ids": req.included_block_ids,
            "page_body": req.page_body,
        }
        gate.set()
        return {"ok": True}

    @app.get("/lint/report")
    async def lint_report():
        from synthadoc.agents.lint_agent import (
            find_orphan_slugs, is_adversarial_hold, LINT_SKIP_SLUGS,
        )
        from synthadoc.cli.lint import _is_reingestable
        from synthadoc.storage.wiki import LifecycleState
        wiki_dir = wiki_root / "wiki"
        pages = list(wiki_dir.glob("*.md"))

        page_texts: dict[str, str] = {p.stem: p.read_text(encoding="utf-8") for p in pages}

        contradiction_details = []
        held_details = []   # contradicted only because the adversarial gate holds them
        for stem, text in page_texts.items():
            if stem in LINT_SKIP_SLUGS:
                continue
            fm_m = _FM_RE.match(text)
            fm: dict = {}
            if fm_m:
                try:
                    fm = load_yaml(fm_m.group(1)) or {}
                except Exception:
                    pass
            # Check only the parsed frontmatter status — a full-text search for
            # "status: contradicted" can produce false positives when old page
            # content or LLM reasoning text is accidentally embedded in the body.
            if is_adversarial_hold(fm.get("status") or "", fm.get("contradiction_note"),
                                   bool(fm.get("lint_warnings"))):
                held_details.append({
                    "slug": stem,
                    "note": fm.get("contradiction_note") or None,
                    "warning_count": len(fm.get("lint_warnings") or []),
                })
            elif fm.get("status") == LifecycleState.CONTRADICTED:
                contradiction_details.append({
                    "slug": stem,
                    "contradiction_note": fm.get("contradiction_note") or None,
                    "unresolved_note": fm.get("unresolved_note") or None,
                })

        # Only active pages are orphan candidates.  Archived, draft, and stale
        # pages with no inbound links are intentionally out of circulation;
        # including them produces misleading noise in the report.
        #
        # Contradicted pages are excluded from the orphan-candidate set but
        # their outgoing [[wikilinks]] still count in the link graph.  Without
        # this, a contradicted page's links disappear from the graph, causing
        # pages it referenced to falsely re-appear as orphans.
        page_bodies: dict[str, str] = {}      # orphan candidates (active only)
        all_page_bodies: dict[str, str] = {}  # link-graph sources (active + contradicted)
        for slug, text in page_texts.items():
            fm_m = _FM_RE.match(text)
            body = text[fm_m.end():] if fm_m else text
            status = ""
            if fm_m:
                try:
                    status = (load_yaml(fm_m.group(1)) or {}).get("status", "")
                except Exception:
                    pass
            if status in {LifecycleState.ACTIVE, ""}:
                page_bodies[slug] = body
                all_page_bodies[slug] = body
            elif status == LifecycleState.CONTRADICTED:
                all_page_bodies[slug] = body
        orphan_slugs = find_orphan_slugs(page_bodies, link_texts=all_page_bodies)

        orphan_details = []
        for slug in orphan_slugs:
            fm_m = _FM_RE.match(page_texts.get(slug, ""))
            fm = {}
            if fm_m:
                try:
                    fm = load_yaml(fm_m.group(1)) or {}
                except Exception:
                    pass
            title = fm.get("title") or slug.replace("-", " ").title()
            tags = fm.get("tags") or []
            if isinstance(tags, list) and tags:
                hint = ", ".join(str(t) for t in tags[:4])
            else:
                hint = title
            orphan_details.append({
                "slug": slug,
                "status": fm.get("status") or "active",
                "index_suggestion": f"- [[{slug}]] — {hint}",
            })

        # Build adversarial_warnings and truncated_sources via WikiStorage.read_page()
        from synthadoc.agents.lint_agent import suggested_reingest_cmd as _src_cmd
        orch = app.state.orch
        wiki_name = wiki_root.name
        adversarial_warnings = []
        truncated_sources = []
        for slug in page_texts:
            if slug in LINT_SKIP_SLUGS:
                continue
            page = orch._store.read_page(slug)
            if not page:
                continue
            if page.lint_warnings:
                suggested_reingests = [
                    redact_text(f'synthadoc ingest "{s.file}" -w {wiki_name}')
                    for s in page.sources
                    if s.file and _is_reingestable(s.file)
                ]
                adversarial_warnings.append({
                    "slug": slug,
                    "warnings": page.lint_warnings,
                    "suggested_reingests": suggested_reingests,
                })
            for src in (page.sources or []):
                if getattr(src, "truncated", False):
                    truncated_sources.append({
                        "slug": slug,
                        "file": redact_text(src.file),
                        "size": src.size,
                        "suggested_reingest": redact_text(_src_cmd(src.file, wiki_name, src.size)),
                        "growth_warning": True,
                    })

        # Citation issues — use shared function (excludes archived pages by default).
        from synthadoc.agents.lint_agent import find_broken_citation_refs as _find_bcr
        extracted_dir = wiki_root / ".synthadoc" / "extracted"
        citation_issues_by_slug = _find_bcr(orch._store, extracted_dir)

        citation_issues = [
            {"slug": slug, "citation": iss["citation"], "reason": iss["reason"]}
            for slug, issues in citation_issues_by_slug.items()
            for iss in issues
        ]

        from fastapi.responses import JSONResponse
        return JSONResponse(
            content={
                "contradictions": [d["slug"] for d in contradiction_details],
                "contradiction_details": contradiction_details,
                "held": [d["slug"] for d in held_details],
                "held_details": held_details,
                "orphans": [d["slug"] for d in orphan_details],
                "orphan_details": orphan_details,
                "adversarial_warnings": adversarial_warnings,
                "truncated_sources": truncated_sources,
                "citation_issues": citation_issues,
                "citation_issues_by_slug": {
                    slug: [{"citation": i["citation"], "reason": i["reason"]} for i in issues]
                    for slug, issues in citation_issues_by_slug.items()
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    _VALID_JOB_SORT = {"created_at", "status", "operation"}
    _VALID_JOB_ORDER = {"asc", "desc"}

    @app.get("/jobs")
    async def list_jobs(request: Request, status: str | None = None, sort: str = "created_at",
                        order: str = "asc"):
        if sort not in _VALID_JOB_SORT:
            raise HTTPException(status_code=400, detail=f"Invalid sort {sort!r}. Valid: {sorted(_VALID_JOB_SORT)}")
        if order not in _VALID_JOB_ORDER:
            raise HTTPException(status_code=400, detail=f"Invalid order {order!r}. Valid: asc, desc")
        try:
            job_status = JobStatus(status) if status else None
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid status {status!r}. Valid values: {[s.value for s in JobStatus]}")
        jobs = await app.state.orch.queue.list_jobs(status=job_status, sort_by=sort, order=order)
        principal = principal_of(request.scope)
        jobs = visible_jobs(jobs, submitter=principal.subject, scopes=principal.scopes)
        return _visible(request, [_job_to_dict(j) for j in jobs])

    @app.get("/jobs/{job_id}")
    async def get_job(job_id: str, request: Request):
        j = await _get_job_or_404(app.state.orch.queue, job_id)
        principal = principal_of(request.scope)
        j = job_or_404(j, job_id, submitter=principal.subject, scopes=principal.scopes)
        return _visible(request, _job_to_dict(j))

    @app.delete("/jobs/{job_id}")
    async def delete_job(job_id: str):
        job = await _get_job_or_404(app.state.orch.queue, job_id)
        if job.status in (JobStatus.PENDING, JobStatus.IN_PROGRESS):
            raise HTTPException(status_code=409, detail=f"Cannot delete a job with status {job.status!r}")
        await app.state.orch.queue.delete(job_id, app.state.orch._audit)
        return {"deleted": job_id}

    @app.post("/jobs/{job_id}/retry")
    async def retry_job(job_id: str):
        job = await _get_job_or_404(app.state.orch.queue, job_id)
        warning = _assert_job_retryable(job)
        await app.state.orch.queue.retry(job_id)
        return {"retried": job_id, **({"warning": warning} if warning else {})}

    @app.post("/jobs/cancel-pending")
    async def cancel_pending_jobs():
        count = await app.state.orch.queue.cancel_pending()
        return {"cancelled": count}

    @app.delete("/jobs")
    async def purge_jobs(older_than: int = 7):
        count = await app.state.orch.queue.purge(older_than_days=older_than)
        return {"purged": count, "older_than_days": older_than}

    @app.post("/jobs/scaffold")
    async def enqueue_scaffold(request: Request, req: ScaffoldRequest):
        try:
            job_id = await app.state.orch.queue.enqueue(
                "scaffold", {"domain": req.domain},
                submitter=principal_of(request.scope).subject,
            )
        except QueueFull:
            raise HTTPException(status_code=429, detail="Queue is full — retry later")
        return {"job_id": job_id}

    @app.get("/audit/history")
    async def audit_history(
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ):
        records, total = await app.state.orch._audit.list_ingests(limit=limit, offset=offset)
        return redact_obj({"records": records, "total": total, "limit": limit, "offset": offset})

    @app.get("/audit/costs")
    async def audit_costs(days: int = 30):
        return redact_obj(await app.state.orch._audit.cost_summary(days=days))

    @app.get("/audit/queries")
    async def audit_queries(
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ):
        records, total = await app.state.orch._audit.list_queries(limit=limit, offset=offset)
        return redact_obj({"records": records, "total": total, "limit": limit, "offset": offset})

    @app.get("/audit/events")
    async def audit_events(
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ):
        records, total = await app.state.orch._audit.list_events(limit=limit, offset=offset)
        return redact_obj({"records": records, "total": total, "limit": limit, "offset": offset})

    @app.post("/context/build")
    async def context_build(req: ContextBuildRequest):
        from synthadoc.agents.context_agent import ContextAgent
        from synthadoc.providers import make_provider
        orch = app.state.orch
        budget = req.token_budget if req.token_budget is not None \
            else orch._cfg.query.context_token_budget
        agent = ContextAgent(
            provider=make_provider("query", orch._cfg),
            store=orch._store,
            search=orch._search,
            token_budget=budget,
        )
        pack = await agent.run(req.goal, token_budget=budget)
        return pack.to_dict()

    # ── Citation Faithfulness Audit ────────────────────────────────────────────

    @app.post("/audit/citations/faithfulness")
    async def audit_citations_faithfulness(request: Request, req: CitationFaithfulnessRequest):
        from synthadoc.agents.citation_faithfulness_agent import estimate_faithfulness_tokens
        from synthadoc.providers.pricing import estimate_cost as _estimate_cost
        from synthadoc.storage.wiki import WikiStorage as _WikiStorage

        orch = app.state.orch
        wiki_root = orch._root
        store = _WikiStorage(wiki_root / "wiki")
        agent_cfg = orch._cfg.agents.resolve("adversarial")

        if req.dry_run:
            from synthadoc.agents.citation_faithfulness_agent import collect_checks_for_pages
            pages_with_checks = collect_checks_for_pages(wiki_root, store, req.page_slug)

            total_citations = sum(len(v) for v in pages_with_checks.values())
            est_tokens = estimate_faithfulness_tokens(pages_with_checks)
            est_cost = _estimate_cost(
                agent_cfg.model,
                input_tokens=est_tokens,
                output_tokens=est_tokens // 5,
                is_local=agent_cfg.is_local,
            )
            return {
                "pages": len(pages_with_checks),
                "citations": total_citations,
                "estimated_tokens": est_tokens,
                "estimated_cost_usd": round(est_cost, 6),
            }

        # Enqueue as a background job so the server stays responsive during long audits
        try:
            job_id = await orch.queue.enqueue(
                "faithfulness",
                {
                    "page_slug": req.page_slug,
                    "stale_only": req.stale_only,
                },
                submitter=principal_of(request.scope).subject,
            )
        except QueueFull:
            raise HTTPException(status_code=429, detail="Queue is full — retry later")
        return {
            "job_id": job_id,
            "message": "Citation faithfulness audit started — poll /jobs/{job_id} for progress.",
        }

    @app.get("/audit/citations/faithfulness/cache")
    async def get_faithfulness_cache():
        from synthadoc.agents.faithfulness_cache import (
            read_cache as _read_cache,
            get_stale_slugs as _get_stale_slugs,
        )
        from synthadoc.storage.wiki import WikiStorage as _WikiStorage

        orch = app.state.orch
        wiki_root = orch._root
        store = _WikiStorage(wiki_root / "wiki")
        cache = _read_cache(wiki_root)
        entries = cache.get("entries", {})
        stale_slugs = _get_stale_slugs(entries, store)

        all_results = []
        checked_at_values: list[str] = []
        for slug, entry in entries.items():
            if entry.get("checked_at"):
                checked_at_values.append(entry["checked_at"])
            entry_checked_at = entry.get("checked_at", "")
            for r in entry.get("results", []):
                all_results.append({
                    "slug": slug,
                    "citation_marker": r.get("citation_marker", ""),
                    "verdict": r.get("verdict", "skipped"),
                    "reason": r.get("reason", ""),
                    "checked_at": entry_checked_at,
                })

        # Most recent audit timestamp across all entries (ISO UTC string or None)
        last_checked_at = max(checked_at_values) if checked_at_values else None

        return {
            "results": all_results,
            "stale_slugs": stale_slugs,
            "total_slugs_cached": len(entries),
            "last_checked_at": last_checked_at,
        }

    # ── Routing ───────────────────────────────────────────────────────────────
    from synthadoc.core.routing import RoutingIndex as _RI

    def _routing_paths() -> tuple[Path, Path]:
        root = app.state.orch._root
        return root, root / "ROUTING.md"

    @app.get("/routing/status")
    async def routing_status():
        root, routing_path = _routing_paths()
        ri = _RI.parse(routing_path)
        exists = routing_path.exists()
        content = routing_path.read_text(encoding="utf-8") if exists else ""
        index_path = root / "wiki" / "index.md"
        unassigned_pages = len(ri.unassigned_slugs(index_path)) if index_path.exists() else 0
        return {
            "exists": exists,
            "branches": len(ri.branches),
            "slugs": sum(len(v) for v in ri.branches.values()),
            "unassigned_pages": unassigned_pages,
            "content": content,
        }

    @app.post("/routing/init")
    async def routing_init():
        root, routing_path = _routing_paths()
        index_path = root / "wiki" / "index.md"
        if routing_path.exists():
            raise HTTPException(409, "ROUTING.md already exists. Delete it first to re-init.")
        if not index_path.exists():
            raise HTTPException(400, "index.md not found — run scaffold first.")
        ri = _RI.from_index_md(index_path)
        ri.save(routing_path)
        content = routing_path.read_text(encoding="utf-8")
        return {
            "branches": len(ri.branches),
            "slugs": sum(len(v) for v in ri.branches.values()),
            "content": content,
        }

    @app.post("/routing/validate")
    async def routing_validate():
        root, routing_path = _routing_paths()
        if not routing_path.exists():
            raise HTTPException(404, "ROUTING.md not found — run Init first.")
        ri = _RI.parse(routing_path)
        existing = {p.stem for p in (root / "wiki").glob("*.md")}
        dangling = ri.validate(existing)
        return {
            "clean": len(dangling) == 0,
            "dangling": [{"branch": b, "slug": s} for b, s in dangling],
        }

    @app.post("/routing/clean")
    async def routing_clean():
        root, routing_path = _routing_paths()
        if not routing_path.exists():
            raise HTTPException(404, "ROUTING.md not found — run Init first.")
        ri = _RI.parse(routing_path)
        existing = {p.stem for p in (root / "wiki").glob("*.md")}
        removed = ri.clean(existing)
        ri.save(routing_path)
        content = routing_path.read_text(encoding="utf-8")
        return {
            "removed": [{"branch": b, "slug": s} for b, s in removed],
            "content": content,
        }

    # ── Staging policy ────────────────────────────────────────────────────────
    def _staging_cfg_path() -> Path:
        return app.state.orch._root / ".synthadoc" / "config.toml"

    @app.get("/staging/policy")
    async def staging_policy_get():
        cfg_path = _staging_cfg_path()
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
        ig = raw.get("ingest", {})
        return {
            "policy": ig.get("staging_policy", "off"),
            "confidence_min": ig.get("staging_confidence_min", "high"),
        }

    @app.post("/staging/policy")
    async def staging_policy_set(req: StagingPolicyRequest):
        from synthadoc.cli.candidates import _patch_toml as _cand_patch_toml
        if req.policy not in STAGING_POLICIES:
            raise HTTPException(400, f"policy must be one of: {', '.join(sorted(STAGING_POLICIES))}")
        if req.confidence_min and req.confidence_min not in STAGING_CONFIDENCE_LEVELS:
            raise HTTPException(400, f"confidence_min must be one of: {', '.join(sorted(STAGING_CONFIDENCE_LEVELS))}")
        cfg_path = _staging_cfg_path()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        updates: dict = {"staging_policy": req.policy}
        if req.confidence_min:
            updates["staging_confidence_min"] = req.confidence_min
        _cand_patch_toml(cfg_path, "ingest", updates)
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        ig = raw.get("ingest", {})
        return {
            "policy": ig.get("staging_policy", "off"),
            "confidence_min": ig.get("staging_confidence_min", "high"),
        }

    # ── Candidates ────────────────────────────────────────────────────────────
    def _cand_dir() -> Path:
        return app.state.orch._root / "wiki" / "candidates"

    def _page_file(folder: Path, slug: str) -> Path:
        """``<folder>/<slug>.md``, only when *slug* names a file directly in that folder."""
        if "/" not in slug and "\\" not in slug and slug not in ("", ".", ".."):
            real_folder = os.path.realpath(folder)
            real = os.path.realpath(os.path.join(real_folder, f"{slug}.md"))
            if os.path.dirname(real) == real_folder:
                return folder / f"{slug}.md"
        raise HTTPException(404, "No such page.")

    def _wiki_dir() -> Path:
        return app.state.orch._root / "wiki"

    def _cand_front(path: Path) -> tuple[dict, str]:
        """(front matter, body) of a staged page. It is unreviewed, so anything unreadable
        counts as no front matter rather than an error."""
        text = path.read_text(encoding="utf-8", errors="replace")
        split = split_frontmatter(text)
        if split is None:
            return {}, text
        try:
            front = load_yaml(split[0])
        except Exception:
            front = None
        return (front if isinstance(front, dict) else {}), split[1]

    def _cand_summary(path: Path, front: dict) -> dict:
        return {
            "slug": path.stem,
            "title": str(front.get("title") or path.stem.replace("-", " ").title()),
            "confidence": str(front.get("confidence", "")),
            "created": str(front.get("created", "")),
            "replaces_existing": (_wiki_dir() / path.name).exists(),
        }

    def _cand_version(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _refuse_if_changed(path: Path, req: Optional[CandidateDecisionRequest]) -> None:
        """An approval is for the text that was read. A caller that sends no version
        (CLI, Obsidian) decides on whatever is there, as before."""
        if req and req.version and req.version != _cand_version(path):
            raise HTTPException(409, "This page changed since you opened it.")

    async def _record_decision(request: Request, event: str, metadata: dict) -> None:
        """Who promoted or discarded a staged page. A failed row does not fail the action,
        which has already happened."""
        principal = principal_of(request.scope)
        try:
            await _audit_event(event, metadata, principal.subject if principal else None)
        except Exception:
            logger.warning("audit: could not record %s", event, exc_info=True)

    async def _record_held_citations(slug: str, citations: Optional[list[dict]]) -> None:
        if citations:
            await app.state.orch._audit.record_claim_citations(slug, citations)

    @app.get("/candidates")
    async def candidates_list():
        cd = _cand_dir()

        def _list() -> list[dict]:
            found = []
            for p in sorted(cd.glob("*.md")) if cd.exists() else []:
                try:
                    found.append(_cand_summary(p, _cand_front(p)[0]))
                except FileNotFoundError:
                    continue                    # decided on since the listing
            return found

        # Every page is read, and the console asks often: keep it off the event loop.
        return await asyncio.to_thread(_list)

    @app.get("/candidates/{slug}")
    async def candidates_read(slug: str, request: Request):
        path = _page_file(_cand_dir(), slug)
        if not path.exists():
            raise HTTPException(404, f"Candidate '{slug}' not found.")
        version = _cand_version(path)
        front, body = _cand_front(path)
        sources = front.get("sources")
        files = [redact_text(str(s["file"])) for s in (sources if isinstance(sources, list) else [])
                 if isinstance(s, dict) and s.get("file")]
        return {**_cand_summary(path, front), "sources": _visible(request, files),
                "body": body.lstrip("\n"), "version": version}

    def _queue_overview_if_empty(background_tasks: BackgroundTasks, cd: Path, action: str) -> None:
        remaining = list(cd.glob("*.md")) if cd.exists() else []
        if not remaining:
            background_tasks.add_task(app.state.orch.refresh_overview)
            logger.info("candidates: %s — no candidates remain, overview.md refresh queued", action)
        else:
            logger.info("candidates: %s — %d candidates remain, overview.md refresh deferred", action, len(remaining))

    @app.post("/candidates/promote-all")
    async def candidates_promote_all(request: Request, background_tasks: BackgroundTasks):
        from synthadoc.cli.candidates import _read_frontmatter as _cand_read_fm
        from synthadoc.cli.candidates import _add_to_index as _cand_add_to_index
        from synthadoc.cli.candidates import _page_title as _cand_page_title
        cd = _cand_dir()
        wd = _wiki_dir()
        pages = sorted(cd.glob("*.md")) if cd.exists() else []
        promoted = []
        new_pages = []  # only pages that didn't already exist in wiki/
        held = []       # claim citations of refreshed pages, recorded after the moves
        for src in pages:                      # no await here: nothing else runs between moves
            dest = wd / src.name
            is_new = not dest.exists()
            try:
                title = _cand_page_title(src)
                shutil.move(str(src), str(dest))
            except FileNotFoundError:
                continue                       # handled elsewhere since the listing
            held.append((src.stem, pending_sources.apply(app.state.orch._root, src.stem)))
            promoted.append((src.stem, title))
            if is_new:
                new_pages.append((src.stem, title))
        if new_pages:
            _cand_add_to_index(wd, new_pages)
        for slug, citations in held:
            await _record_held_citations(slug, citations)
        added = {s for s, _ in new_pages}
        for slug, _ in promoted:
            await _record_decision(request, "candidate_promoted",
                                   {"slug": slug, "updated": slug not in added})
        if promoted:
            _queue_overview_if_empty(background_tasks, cd, f"promoted {len(promoted)} page(s) to wiki")
            orch = app.state.orch
            await orch.wiki_changed()
            background_tasks.add_task(orch.link_promoted_pages, [s for s, _ in promoted])
            background_tasks.add_task(orch.route_promoted_pages, [s for s, _ in new_pages])
        return {"promoted": [s for s, _ in promoted], "count": len(promoted)}

    @app.post("/candidates/discard-all")
    async def candidates_discard_all(request: Request, background_tasks: BackgroundTasks):
        cd = _cand_dir()
        pages = sorted(cd.glob("*.md")) if cd.exists() else []
        discarded = []
        for src in pages:
            try:
                src.unlink()
            except FileNotFoundError:
                continue                       # handled elsewhere since the listing
            discarded.append(src.stem)
        for slug in discarded:
            pending_sources.drop(app.state.orch._root, slug)
            await _record_decision(request, "candidate_discarded", {"slug": slug})
        if discarded:
            background_tasks.add_task(app.state.orch.refresh_overview)
            logger.info("candidates: discarded %d page(s) — overview.md refresh queued", len(discarded))
        return {"discarded": discarded, "count": len(discarded)}

    @app.post("/candidates/{slug}/promote")
    async def candidates_promote_one(slug: str, request: Request, background_tasks: BackgroundTasks,
                                     req: Optional[CandidateDecisionRequest] = None):
        from synthadoc.cli.candidates import _add_to_index as _cand_add_to_index
        from synthadoc.cli.candidates import _page_title as _cand_page_title
        cd = _cand_dir()
        wd = _wiki_dir()
        src = _page_file(cd, slug)
        if not src.exists():
            raise HTTPException(404, f"Candidate '{slug}' not found.")
        _refuse_if_changed(src, req)
        dest = wd / src.name
        is_new = not dest.exists()
        title = _cand_page_title(src)
        shutil.move(str(src), str(dest))
        await _record_held_citations(slug, pending_sources.apply(app.state.orch._root, slug))
        if is_new:
            _cand_add_to_index(wd, [(slug, title)])
        await _record_decision(request, "candidate_promoted", {"slug": slug, "updated": not is_new})
        _queue_overview_if_empty(background_tasks, cd, f"promoted slug={slug} to wiki")
        orch = app.state.orch
        await orch.wiki_changed()
        background_tasks.add_task(orch.link_promoted_pages, [slug])
        if is_new:
            background_tasks.add_task(orch.route_promoted_pages, [slug])
        return {"slug": slug, "promoted": True, "updated": not is_new}

    @app.post("/candidates/{slug}/discard")
    async def candidates_discard_one(slug: str, request: Request, background_tasks: BackgroundTasks,
                                     req: Optional[CandidateDecisionRequest] = None):
        cd = _cand_dir()
        src = _page_file(cd, slug)
        if not src.exists():
            raise HTTPException(404, f"Candidate '{slug}' not found.")
        _refuse_if_changed(src, req)
        src.unlink()
        pending_sources.drop(app.state.orch._root, slug)
        await _record_decision(request, "candidate_discarded", {"slug": slug})
        _queue_overview_if_empty(background_tasks, cd, f"discarded slug={slug}")
        return {"slug": slug, "discarded": True}

    # ── Provenance ────────────────────────────────────────────────────────────
    def _mask_source_file(rows: list) -> list:
        """Display form of each row's source: a stored URL may carry a secret parameter."""
        return [{**row, "source_file": redact_text(row["source_file"])}
                if isinstance(row.get("source_file"), str) else row for row in rows]

    @app.get("/provenance/citations")
    async def provenance_citations(
        request: Request,
        page: str = "",
        source: str = "",
        broken: bool = False,
        limit: int = 50,
        offset: int = 0,
        sort: str = "ingested_at",
        order: str = "desc",
    ):
        audit = app.state.orch._audit
        if broken:
            total = await audit.count_citation_failures(page_slug=page or None)
            rows = await audit.list_citation_failures(limit=limit, offset=offset)
            return {"total": total, "citations": _mask_source_file(rows)}
        total = await audit.count_citations(
            page_slug=page or None,
            source_file=source or None,
        )
        rows = await audit.list_citations(
            page_slug=page or None,
            source_file=source or None,
            limit=limit,
            offset=offset,
            sort=sort,
            order=order,
        )
        # The excerpt is stored page text, which outlives an edit or a retract of the page,
        # so it needs the same scope as page history. Source and line numbers stay readable.
        if not _may(request, "operate"):
            rows = [{**row, "claim_excerpt": ""} for row in rows]
        return {"total": total, "citations": _mask_source_file(rows)}

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    @app.get("/lifecycle/pages")
    async def lifecycle_pages():
        orch = app.state.orch
        audit = orch._audit
        cdir = _cand_dir()
        pages = await audit.get_live_page_states(orch._store.page_exists)
        pages = [
            p for p in pages
            if not (cdir / f"{p['slug']}.md").exists()
            and p["slug"].lower() not in _SCAFFOLD_SLUG_LOWER
        ]
        return {"pages": pages}

    @app.get("/lifecycle/status")
    async def lifecycle_status():
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS, split_held_from_lifecycle_counts
        orch = app.state.orch
        audit = orch._audit
        counts: dict[str, int] = {"draft": 0, "active": 0, "contradicted": 0, "stale": 0, "archived": 0}
        # Exclude system slugs (LINT_SKIP_SLUGS) so lifecycle totals match the
        # Pages count in /status, which applies the same exclusion list.
        _live = lambda slug: slug not in LINT_SKIP_SLUGS and orch._store.page_exists(slug)
        counts.update(await audit.get_live_lifecycle_summary(_live))
        # Pages the adversarial gate holds are not contradictions: count them apart.
        await split_held_from_lifecycle_counts(counts, audit, orch._store, _live)
        # Split draft into wiki-domain drafts vs staged-in-candidates drafts.
        if counts.get("draft", 0) > 0:
            cdir = _cand_dir()
            all_states = await audit.get_live_page_states(_live)
            in_cand = sum(1 for p in all_states
                          if p["state"] == "draft" and (cdir / f"{p['slug']}.md").exists())
            if in_cand:
                counts["draft"] = counts["draft"] - in_cand
                counts["draft_candidates"] = in_cand
        # Pages on disk that have never been linted have no page_states row.
        all_pages = [s for s in orch._store.list_pages() if s not in LINT_SKIP_SLUGS]
        unlinted = len(all_pages) - sum(counts.values())
        if unlinted > 0:
            counts["unlinted"] = unlinted
        # Orphan count and broken wikilinks both need page body content.
        # Build the content maps in one pass and reuse for both computations.
        # Live graph computation (same as GET /lint/report) so newly ingested
        # active pages appear without requiring a lint run first.
        from synthadoc.agents.lint_agent import find_broken_wikilink_refs as _find_broken, find_orphan_slugs as _find_orphans
        from synthadoc.storage.wiki import LifecycleState as _LS
        _all_slugs = set(orch._store.list_pages())
        _bwl_states = await orch._audit.get_live_page_states(orch._store.page_exists)

        def _page_health_counts() -> dict[str, int]:
            """Orphans, broken wikilinks/citations and content-health issues —
            every page is read, so this runs off the event loop."""
            health: dict[str, int] = {}
            _active_scan: dict[str, str] = {}      # active pages — orphan candidates + wikilink sources
            _all_content_scan: dict[str, str] = {} # active + contradicted — full link graph for orphan check
            for _p in _bwl_states:
                if _p["slug"] in LINT_SKIP_SLUGS:
                    continue
                _pstate = _p.get("state", "")
                _page = orch._store.read_page(_p["slug"])
                if _page and _page.content:
                    if _pstate == _LS.ACTIVE:
                        _active_scan[_p["slug"]] = _page.content
                        _all_content_scan[_p["slug"]] = _page.content
                    elif _pstate == _LS.CONTRADICTED:
                        _all_content_scan[_p["slug"]] = _page.content
            orphan = len(_find_orphans(_active_scan, link_texts=_all_content_scan))
            if orphan > 0:
                health["orphan"] = orphan
            _broken = _find_broken(_active_scan, _all_slugs)
            _broken_total = sum(len(refs) for refs in _broken.values())
            if _broken_total > 0:
                health["broken_wikilinks"] = _broken_total
            # Broken source citations: active pages only (consistent with other health chips).
            # find_broken_citation_refs also excludes archived pages by default.
            from synthadoc.agents.lint_agent import find_broken_citation_refs as _find_broken_cite
            _extracted_dir = wiki_root / ".synthadoc" / "extracted"
            _broken_cite = _find_broken_cite(orch._store, _extracted_dir, slugs=list(_active_scan))
            _broken_cite_total = sum(len(issues) for issues in _broken_cite.values())
            if _broken_cite_total > 0:
                health["broken_citations"] = _broken_cite_total
            _content_health_total = orch._store.count_content_health_issues(exclude_types=REPORT_ONLY_ISSUE_TYPES)
            if _content_health_total > 0:
                health["content_health"] = _content_health_total
            return health

        counts.update(await asyncio.to_thread(_page_health_counts))
        return counts

    @app.get("/lifecycle/drafts")
    async def lifecycle_drafts():
        """Pages waiting for lint to publish them. Separate from /lifecycle/status
        because the console asks often, and this reads only what changed."""
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
        count = await asyncio.to_thread(app.state.orch._store.count_draft_pages, LINT_SKIP_SLUGS)
        return JSONResponse(content={"count": count}, headers=_NO_STORE)

    @app.get("/lifecycle/events")
    async def lifecycle_events(
        slug: str = "",
        to_state: str = "",
        limit: int = 50,
        offset: int = 0,
    ):
        audit = app.state.orch._audit
        events, total = await audit.get_lifecycle_events(
            slug=slug or None,
            to_state=to_state or None,
            limit=limit,
            offset=offset,
        )
        events = [e for e in events if e["slug"].lower() not in _SCAFFOLD_SLUG_LOWER]
        return {"events": events, "total": total}

    @app.post("/lifecycle/transition")
    async def lifecycle_transition(req: LifecycleTransitionRequest):
        orch = app.state.orch
        _page_file(_wiki_dir(), req.slug)             # refuse names that are not a page
        if _page_file(_cand_dir(), req.slug).exists():
            raise HTTPException(
                status_code=422,
                detail=(
                    f"'{req.slug}' is in candidates/ and has not been promoted yet. "
                    f"Run: synthadoc candidates promote {req.slug}"
                ),
            )
        page = orch._store.read_page(req.slug)
        if not page:
            raise HTTPException(status_code=404, detail=f"Page not found: {req.slug}")
        from_state = page.status
        from synthadoc.storage.wiki import (
            validate_lifecycle_transition, clear_stale_fix_record_on_fresh_contradiction,
            LifecycleState,
        )
        err = validate_lifecycle_transition(from_state, req.to_state)
        if err:
            raise HTTPException(status_code=422, detail=err)
        if req.superseded_by:
            if req.to_state != LifecycleState.ARCHIVED:
                raise HTTPException(
                    status_code=422,
                    detail="superseded_by is only valid when to_state='archived'",
                )
            if req.superseded_by == req.slug:
                raise HTTPException(
                    status_code=422,
                    detail="superseded_by cannot reference the page itself",
                )
            try:
                superseded_by_exists = orch._store.page_exists(req.superseded_by)
            except PermissionError:
                superseded_by_exists = False
            if not superseded_by_exists:
                raise HTTPException(
                    status_code=404,
                    detail=f"superseded_by target not found: {req.superseded_by}",
                )
        clear_stale_fix_record_on_fresh_contradiction(page, from_state, req.to_state)
        page.status = req.to_state
        if req.to_state == LifecycleState.ARCHIVED:
            if req.superseded_by:
                page.superseded_by = req.superseded_by
        else:
            page.superseded_by = None
        orch._store.write_page(req.slug, page)
        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).isoformat()
        audit = app.state.orch._audit
        await audit.set_page_state(req.slug, req.to_state, TriggerSource.USER)
        await audit.record_lifecycle_event(req.slug, from_state, req.to_state,
                                            req.reason, TriggerSource.USER,
                                            content_snapshot=page.content, force=True)
        cascade_affected: list[str] = []
        if req.to_state == LifecycleState.ARCHIVED:
            from synthadoc.agents.lint_agent import cascade_archive
            cascade_affected = await cascade_archive(
                req.slug, orch._store, audit_db=audit, trigger_source=TriggerSource.USER
            )
        # Bump epoch after cascade so the new epoch reflects all writes (primary page +
        # any cascade-archived pages) atomically.  wiki_changed() also invalidates the
        # BM25 corpus so the next search sees the updated lifecycle states.
        await orch.wiki_changed()
        return {
            "slug": req.slug,
            "from_state": from_state,
            "to_state": req.to_state,
            "timestamp": ts,
            "cascade_links_removed_from": cascade_affected,
        }

    @app.get("/pages/{slug}/history")
    async def page_snapshot_history(
        slug: str,
        response: Response,
        index: Optional[int] = None,
        include_content: bool = False,
    ):
        response.headers["Cache-Control"] = "no-store"
        audit = app.state.orch._audit
        if index is not None:
            snap = await audit.get_snapshot_by_index(slug, index)
            if snap is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Snapshot index {index} not found for '{slug}'",
                )
            result = {
                "slug": slug,
                "index": snap["index"],
                "timestamp": snap["timestamp"],
                "from_state": snap["from_state"],
                "to_state": snap["to_state"],
                "reason": snap["reason"],
                "triggered_by": snap["triggered_by"],
                "content_length": len(snap["content_snapshot"] or ""),
            }
            if include_content:
                result["content"] = snap["content_snapshot"]
            return result
        snapshots = await audit.list_page_snapshots(slug)
        return {
            "slug": slug,
            "snapshots": [
                {
                    "index": s["index"],
                    "timestamp": s["timestamp"],
                    "from_state": s["from_state"],
                    "to_state": s["to_state"],
                    "reason": s["reason"],
                    "triggered_by": s["triggered_by"],
                    "content_length": s["content_length"],
                }
                for s in snapshots
            ],
        }

    @app.get("/snapshots")
    async def get_all_snapshots(slug: Optional[str] = None) -> JSONResponse:
        rows = await app.state.orch._audit.list_all_snapshots(slug_filter=slug)
        rows = [r for r in rows if r["slug"].lower() not in _SCAFFOLD_SLUG_LOWER]
        return JSONResponse({"snapshots": rows}, headers={"Cache-Control": "no-store"})

    @app.post("/lifecycle/events/purge")
    async def purge_lifecycle_events_endpoint(req: PurgeEventsRequest) -> JSONResponse:
        await app.state.orch._audit.purge_lifecycle_events(
            before_date=req.before_date,
            keep_latest=req.keep_latest,
        )
        return JSONResponse({"purged": True}, headers={"Cache-Control": "no-store"})

    @app.delete("/pages/{slug}/history")
    async def delete_slug_history(slug: str):
        """Delete all lifecycle events (including snapshots) for a slug.

        Intended for test teardown — removes DB rows without touching the wiki file.
        Returns the number of rows deleted.
        """
        audit = app.state.orch._audit
        deleted = await audit.delete_slug_events(slug)
        await audit.delete_graph_node(slug)
        return JSONResponse(
            {"slug": slug, "deleted": deleted},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/pages/{slug}/rollback")
    async def page_rollback(slug: str, req: RollbackRequest, response: Response):
        response.headers["Cache-Control"] = "no-store"
        orch = app.state.orch
        audit = orch._audit

        page = orch._store.read_page(slug)
        if page is None:
            raise HTTPException(status_code=404, detail=f"Page not found: {slug}")

        snap = await audit.get_snapshot_by_index(slug, req.index)
        if snap is None or snap.get("content_snapshot") is None:
            raise HTTPException(
                status_code=404,
                detail=f"Snapshot index {req.index} not found for '{slug}'",
            )

        current_content = page.content
        current_state = page.status

        # Record the pre-rollback state as a new snapshot (makes rollback undoable).
        # force=True: the undo checkpoint must always be stored, even if content
        # matches the last snapshot (e.g. rolling back to the activation snapshot).
        await audit.record_lifecycle_event(
            slug, current_state, current_state,
            f"rollback:{req.index}:{req.reason}",
            TriggerSource.USER,
            content_snapshot=current_content,
            force=True,
        )
        rollback_event_index = 1  # always 1: newest id → index 1 (ORDER BY id DESC)

        # Restore page body from the snapshot.
        # Strip frontmatter in case the snapshot was captured before the fix
        # that normalised stored content to body-only; write_page adds its own
        # frontmatter, so restoring a snapshot that still contains frontmatter
        # would produce a double-frontmatter file.
        from synthadoc.storage.log import strip_frontmatter
        page.content = strip_frontmatter(snap["content_snapshot"])
        orch._store.write_page(slug, page)
        await orch.wiki_changed()

        return {
            "slug": slug,
            "snapshot_index": req.index,
            "snapshot_timestamp": snap["timestamp"],
            "restored_chars": len(snap["content_snapshot"]),
            "rollback_event_index": rollback_event_index,
        }

    @app.post("/pages/{slug}/snapshot")
    async def create_page_snapshot(slug: str, req: SnapshotRequest, response: Response):
        """Record a content snapshot for *slug* only when content has changed.

        Called by the Obsidian plugin on vault modify events so manual edits that
        don't trigger a lifecycle transition are still snapshotted for rollback.
        Returns {slug, recorded: true/false}.
        """
        response.headers["Cache-Control"] = "no-store"
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
        if slug in LINT_SKIP_SLUGS or not app.state.orch._store.page_exists(slug):
            return {"slug": slug, "recorded": False}
        audit = app.state.orch._audit
        recorded = await audit.snapshot_if_changed(
            slug, req.content, TriggerSource.MANUAL_EDIT, req.reason
        )
        return {"slug": slug, "recorded": recorded}

    @app.post("/retract/apply")
    async def retract_apply(req: RetractApplyRequest):
        """Mask leaked values in *slugs* everywhere they hide, then invalidate once.

        Covers the page body, lifecycle snapshots, claim citations and ingest sidecars
        via ``apply_retract()``. The cache is invalidated only when a page was masked.
        """
        from synthadoc.core.retract import SensitiveScanner, apply_retract, apply_retract_candidates
        orch = app.state.orch
        wd = _wiki_dir()
        for slug in req.slugs:
            _page_file(wd, slug)  # refuse names that are not a page — before any masking
        for slug in req.candidate_slugs:
            _page_file(wd / "candidates", slug)
        scanner = SensitiveScanner(orch._cfg.security)
        result = await apply_retract(orch._store, orch._audit, orch._root, scanner, req.slugs)
        staged = await apply_retract_candidates(
            orch._audit, orch._root, scanner, req.candidate_slugs)
        result.pages_masked += staged.pages_masked
        result.lines_changed += staged.lines_changed
        result.sidecars_masked += staged.sidecars_masked
        if result.pages_masked > 0:
            await orch.wiki_changed()
        return {
            "pages_masked": result.pages_masked, "lines_changed": result.lines_changed,
            "snapshots_masked": result.snapshots_masked, "citations_masked": result.citations_masked,
            "sidecars_masked": result.sidecars_masked,
        }

    # ── Export ────────────────────────────────────────────────────────────────
    @app.post("/export")
    async def export_wiki(req: ExportRequest):
        from synthadoc.core.export import ExportAgent, ExportOptions, EXPORT_FORMATS
        if req.format not in EXPORT_FORMATS:
            raise HTTPException(status_code=422,
                                detail=f"Unknown format: {req.format!r}")
        agent = ExportAgent(
            store=app.state.orch._store,
            wiki_root=wiki_root,
            wiki_name=wiki_root.name,
            audit_db_path=wiki_root / ".synthadoc" / "audit.db",
            routing_path=wiki_root / "ROUTING.md",
        )
        opts = ExportOptions(
            format=req.format,
            status_filter=req.status_filter,
            context_pack=req.context_pack,
        )
        content = await agent.run(opts)
        if req.format == "okf":
            import json as _json
            return Response(
                content=_json.dumps(content, ensure_ascii=False),
                media_type="application/json",
            )
        _CONTENT_TYPES = {
            "llms.txt":      "text/plain; charset=utf-8",
            "llms-full.txt": "text/plain; charset=utf-8",
            "graphml":       "application/xml",
            "json":          "application/json",
        }
        return Response(content=content, media_type=_CONTENT_TYPES[req.format])

    # Serve the React web UI for /app and /app/* paths.
    _web_dist = _find_dist_dir()
    if _web_dist.exists() and (_web_dist / "index.html").is_file():
        from fastapi.staticfiles import StaticFiles
        from fastapi.responses import FileResponse, RedirectResponse
        _assets = _web_dist / "assets"
        if _assets.exists():
            app.mount("/app/assets", StaticFiles(directory=str(_assets)), name="web_assets")

        # The files of the build that are neither the page nor under assets/ (the theme
        # script, the icons), by the path they are requested under.
        _build_files = {
            f.relative_to(_web_dist).as_posix(): f
            for f in _web_dist.rglob("*")
            if f.is_file() and f.name != "index.html"
            and f.relative_to(_web_dist).parts[0] != "assets"
        }

        @app.get("/app")
        async def spa_root():
            return RedirectResponse(url="/app/", status_code=307)

        @app.get("/app/")
        @app.get("/app/{path:path}")
        async def spa(path: str = ""):
            # A file of the build (the theme script, the icon) is served as itself; any other
            # path is a client-side route and gets the page. The request path is only ever a
            # key into the table above, never joined onto a folder, so it cannot name a file
            # outside the build.
            served = _build_files.get(path)
            if served is not None:
                return FileResponse(str(served), headers={"Cache-Control": "no-cache"})
            return FileResponse(
                str(_web_dist / "index.html"),
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
    else:
        @app.get("/app")
        @app.get("/app/{path:path}")
        async def spa_not_built(path: str = ""):
            return Response(
                content="Web UI not built. Run: cd web-ui && npm run build",
                status_code=503,
                media_type="text/plain",
            )

    return app
