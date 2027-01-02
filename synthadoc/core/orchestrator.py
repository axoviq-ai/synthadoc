# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import logging

from synthadoc.config import Config, load_config
from synthadoc.utils import atomic_write_text
from synthadoc.errors import DomainBlockedException, SiteRateLimited
from synthadoc.security.redact import source_url_warnings
from synthadoc.security.ssrf import ResponseTooLarge, SsrfBlocked
from synthadoc.core.cache import CacheManager
from synthadoc.core.domain_guard import load_blocked_domains, is_domain_blocked
from synthadoc.core.cost_guard import CostGuard, CostEstimate, CostGateError
from synthadoc.core.hooks import HookExecutor
from synthadoc.core.queue import JobQueue
from synthadoc.observability.telemetry import get_tracer, setup_telemetry
from synthadoc.providers import describe_provider, make_provider
from synthadoc.providers.pricing import estimate_cost
from synthadoc.storage.log import AuditDB, LogWriter
from synthadoc.storage.search import HybridSearch, fastembed_installed
from synthadoc.storage.wiki import WikiStorage

logger = logging.getLogger(__name__)

# Intent prefixes accepted on manifest lines (matched case-insensitively).
_MANIFEST_INTENT_PREFIXES = (
    "search for:", "find on the web:", "look up:", "web search:",
    "browse:", "fetch url:", "web page:", "website:",
)


def _read_manifest(path: Path) -> list[str] | None:
    """Return source lines from a .txt manifest, or None if the file is not a manifest.

    A file qualifies as a manifest when every non-empty, non-comment line is one of:
    - an http/https URL
    - a recognised intent phrase (e.g. "search for: …")
    - a file path that exists on disk (resolved relative to the manifest's directory)

    A file with no content lines does NOT qualify (avoid treating empty .txt as manifest).
    """
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return None

    content_lines = [l.strip() for l in raw_lines if l.strip() and not l.strip().startswith("#")]
    if not content_lines:
        return None

    base = path.parent
    for line in content_lines:
        lower = line.lower()
        if line.startswith(("http://", "https://")):
            continue
        if any(lower.startswith(p) for p in _MANIFEST_INTENT_PREFIXES):
            continue
        candidate = Path(line)
        resolved = candidate if candidate.is_absolute() else (base / candidate)
        try:
            path_exists = resolved.exists()
        except OSError:
            # ENAMETOOLONG (errno 63) or other OS error — line can't be a valid path
            path_exists = False
        if path_exists:
            continue
        return None  # line is not a URL, intent, or valid path — not a manifest

    return content_lines


def _resolve_manifest_source(line: str, base: Path) -> str:
    """Convert a manifest line to the absolute form expected by the ingest pipeline."""
    lower = line.lower()
    if line.startswith(("http://", "https://")) or any(
        lower.startswith(p) for p in _MANIFEST_INTENT_PREFIXES
    ):
        return line  # URLs and intent phrases pass through unchanged
    candidate = Path(line)
    return str(candidate if candidate.is_absolute() else (base / candidate).resolve())


def _make_query_provider(cfg: Config, timeout_seconds: int):
    """Build the "query" provider with its HTTP timeout floor raised to match
    the caller's own outer deadline.

    +30s so the provider's own HTTP client timeout never fires before that
    outer deadline (asyncio.wait_for in query(), asyncio.timeout_at in
    http_server's query_stream route) — otherwise a slow provider (e.g.
    local Ollama on CPU) raises a raw httpx.ReadTimeout instead of the
    clean "Query timed out" path. Shared by query() and query_stream(),
    which otherwise enforce that same outer deadline in different ways.
    """
    min_timeout = timeout_seconds + 30 if timeout_seconds > 0 else None
    return make_provider("query", cfg, min_timeout=min_timeout)


# A website's 429: the wait without a Retry-After, and the longest one honoured.
_SITE_WAIT_SECONDS = 60
_SITE_WAIT_LIMIT = 3600

class Orchestrator:
    def __init__(self, wiki_root: Path, config: Optional[Config] = None) -> None:
        self._root = wiki_root
        self._cfg = config or load_config(
            project_config=wiki_root / ".synthadoc" / "config.toml")
        sd = wiki_root / ".synthadoc"
        sd.mkdir(parents=True, exist_ok=True)
        (sd / "logs").mkdir(exist_ok=True)

        self._queue  = JobQueue(sd / "jobs.db",
                                max_retries=self._cfg.queue.max_retries,
                                backoff_base_seconds=self._cfg.queue.backoff_base_seconds,
                                enforce=self._cfg.auth.enforce)
        self.queue   = self._queue
        self._audit  = AuditDB(sd / "audit.db")
        self._cache  = CacheManager(sd / "cache.db")
        self._store  = WikiStorage(wiki_root / "wiki")
        self._search = HybridSearch(
            self._store, sd / "embeddings.db",
            search_cfg=self._cfg.search,
        )
        self._log    = LogWriter(wiki_root / "log.md")
        # One link pass at a time: each promote request queues its own, and passes that overlap
        # rewrite the same neighbouring pages (one overwrites the other's links, and on Windows
        # a reader can hit a page mid-replace).
        self._link_pass_lock = asyncio.Lock()
        self._cost   = CostGuard(self._cfg.cost)
        self._hooks  = HookExecutor(self._cfg.hooks)
        self._wiki_epoch: int = 0
        # Serializes concurrent read-modify-write on blocked_domains.json
        self._block_domain_lock = asyncio.Lock()
        setup_telemetry(sd / "logs" / "traces.jsonl")

    def _bump_epoch(self) -> None:
        self._wiki_epoch += 1

    async def wiki_changed(self) -> None:
        """Bump the cache epoch, persist it, and invalidate the BM25 search index.

        Every write path that modifies wiki content must call this once so that:
        - The in-process query cache stops serving stale answers for this wiki.
        - Peer wikis building cross-wiki cache keys see a new epoch number and
          therefore a different key — they will not serve answers from before the
          change.
        - Epoch numbers never decrease (saved + 1 on restart), so a restarted wiki
          can never accidentally re-use an epoch number whose cached answers belong
          to different content.
        """
        self._bump_epoch()
        if self._cache._conn is not None:
            await self._cache.save_epoch(self._wiki_epoch)
        self._search.invalidate_index()

    async def init(self) -> None:
        await self._queue.init(stale_pending_seconds=self._cfg.server.job_timeout_seconds * 2)
        await self._audit.init()
        await self._cache.init()
        # Restore the epoch from the last saved value, then immediately add 1.
        # This guarantees epoch numbers never repeat across restarts: even if the
        # wiki changed while the server was stopped (Obsidian edits, git pull, file
        # copy), the new run starts at a strictly higher epoch so old cache entries
        # for epoch N can never be served when the content has changed.
        saved = await self._cache.get_saved_epoch()
        self._wiki_epoch = saved + 1
        await self._cache.save_epoch(self._wiki_epoch)
        self._log_agent_config()
        if self._search.vectors_requested():
            try:
                await self._search.init_vector()
            except ImportError:
                # "auto" means "use embeddings if available": stay quiet about it.
                log = logger.info if self._cfg.search.vector == "auto" else logger.warning
                log('Vector search needs fastembed, which is not installed — using BM25 only. '
                    'Install with: pip install "synthadoc[vectors]"')
            else:
                logger.info("Vector search: enabled (model: BAAI/bge-small-en-v1.5) — "
                            "checking embeddings in the background (BM25 only until that finishes)")
                self._search.schedule_embedding_sync()
        elif fastembed_installed():
            # e.g. a wiki created before "auto" became the default, in the Docker
            # image that ships the model: say how to turn it on.
            logger.info("Semantic search is available but off. To turn it on, set "
                        'vector = "auto" under [search] in .synthadoc/config.toml and restart.')

    async def close(self) -> None:
        await self._search.close()
        await self._cache.close()
        await asyncio.sleep(0.05)  # allow in-flight aiosqlite thread callbacks to post before loop teardown

    async def __aenter__(self) -> "Orchestrator":
        await self.init()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def _log_agent_config(self) -> None:
        """Log the effective provider/model for each named agent slot at startup."""
        slots = ["default", "ingest", "query", "lint", "skill", "adversarial", "workflow"]
        parts = []
        seen: dict[str, str] = {}
        for slot in slots:
            cfg = self._cfg.agents.resolve(slot)
            label = f"{cfg.provider}/{cfg.model}"
            raw = getattr(self._cfg.agents, slot, None)
            if slot == "default" or raw is not None:
                parts.append(f"{slot}={label}")
                seen[slot] = label
        logger.info("LLM agents — %s", " | ".join(parts))

    async def ingest(self, source: str, *, owner: str, force: bool = False,
                     max_results: int | None = None,
                     max_source_chars: int | None = None,
                     refresh: bool = False) -> str:
        """Enqueue an ingest job. The server worker loop executes it.

        *owner* is the caller's ``Principal.subject`` (step 8) — required, no default,
        so a caller that forgets it fails immediately rather than enqueueing an
        untracked job. Reached only from chat and MCP (never an HTTP route directly).
        """
        payload: dict = {"source": source, "force": force}
        if refresh:
            payload["refresh"] = True
        if max_results is not None:
            payload["max_results"] = max_results
        if max_source_chars is not None:
            payload["max_source_chars"] = max_source_chars
        return await self._queue.enqueue("ingest", payload, submitter=owner)

    async def resume(self) -> int:
        """Re-enqueue all pending and failed jobs."""
        from synthadoc.core.queue import JobStatus
        jobs = await self._queue.list_jobs(status=JobStatus.PENDING)
        jobs += await self._queue.list_jobs(status=JobStatus.FAILED)
        for job in jobs:
            await self._queue.retry(job.id)
        return len(jobs)

    def runtime_config(self):
        """Config re-read from disk so staging_policy, allow_private_urls and other
        runtime settings take effect without a server restart."""
        cfg_path = self._root / ".synthadoc" / "config.toml"
        return load_config(project_config=cfg_path) if cfg_path.exists() else self._cfg

    async def _run_ingest(self, job_id: str, source: str, auto_confirm: bool, *,
                          submitter: str,
                          force: bool = False, bust_cache: bool | None = None,
                          max_results: int | None = None,
                          max_source_chars: int | None = None,
                          refresh: bool = False) -> None:
        """*submitter* is this job's own submitter (its parent's, for a child job),
        threaded in by the worker loop from the dequeued ``Job`` row — used only to
        attribute the two ``enqueue_many`` fan-outs below to the same submitter."""
        # auto_confirm is reserved for when user-facing confirmation prompts are added.
        from synthadoc.agents.ingest_agent import IngestAgent
        from synthadoc.skills.web_search.scripts.main import _INTENT_RE as _WEB_SEARCH_RE

        # Guard: template intake forms (raw_sources/template-*.md) are reference copies
        # installed by `synthadoc install --template`.  They must never be ingested —
        # not even when force=True — because they are blank form shells, not real content.
        # This check runs before any other processing so it catches every code path:
        # single-file CLI, --file manifest, Obsidian UI, WebUI, and direct API calls.
        if not source.startswith(("http://", "https://")):
            _src_name = Path(source).name
            if _src_name.startswith("template-") and _src_name.lower().endswith(".md"):
                await self._queue.skip(
                    job_id,
                    f"'{_src_name}' is a domain-template intake form and must not be ingested. "
                    "Copy and rename the file, then ingest the renamed copy.",
                )
                return

        # Guard: skip URLs whose domain was previously auto-blocked (e.g. HTTP 401/403).
        # Covers every ingest entry point: CLI, WebUI, Obsidian, and resolver tool calls.
        # To re-enable a domain, remove it from .synthadoc/blocked_domains.json.
        if source.startswith(("http://", "https://")):
            if is_domain_blocked(source, self._root):
                from urllib.parse import urlparse as _urlparse
                _host = _urlparse(source).hostname or source
                await self._queue.skip(
                    job_id,
                    f"Domain '{_host}' is in blocked_domains.json — skipping ingest. "
                    "To re-enable it, remove the entry from .synthadoc/blocked_domains.json.",
                )
                return

        # Warn only (refusal waits for live-source registration): the URL is stored as given.
        # Deliberately not a duplicate of the check in /jobs/ingest: that one tells the person
        # who typed the URL; this one runs here so scheduled ingests and web-search children are covered.
        source_warnings = source_url_warnings(source)
        for warning in source_warnings:
            logger.warning("ingest: %s", warning)

        try:
            cfg = self.runtime_config()
            # Apply per-run override without mutating the global config object.
            if max_source_chars is not None:
                import copy as _copy
                cfg = _copy.deepcopy(cfg)
                cfg.ingest.max_source_chars = max_source_chars

            # Manifest expansion: a .txt file where every line is a URL / intent / path
            # is treated as a batch source list — fan out into one child job per line.
            _src_path = Path(source) if not source.startswith(("http://", "https://")) else None
            if _src_path and _src_path.suffix.lower() == ".txt" and _src_path.exists():
                _manifest_lines = _read_manifest(_src_path)
                if _manifest_lines is not None:
                    await self._queue.update_progress(job_id, {"phase": "expanding_manifest"})
                    _resolved = [_resolve_manifest_source(l, _src_path.parent)
                                 for l in _manifest_lines]
                    if max_results is not None:
                        _resolved = _resolved[:max_results]
                    child_ids = await self._queue.enqueue_many(
                        "ingest",
                        [{"source": s, "force": force} for s in _resolved],
                        submitter=submitter,
                    )
                    await self._queue.complete(job_id, result={
                        "pages_created": [], "pages_updated": [], "pages_flagged": [],
                        "child_sources_enqueued": len(_resolved),
                        "child_job_ids": child_ids,
                        "tokens_used": 0, "cost_usd": 0.0,
                        "manifest": str(_src_path),
                    })
                    logger.info("Manifest %s expanded into %d child jobs", _src_path, len(_resolved))
                    return

            _is_web_search = bool(_WEB_SEARCH_RE.match(source))
            if _is_web_search:
                await self._queue.update_progress(job_id, {"phase": "searching"})

            if await self._pre_check_ingest_cost(job_id, source, cfg):
                return

            # Resolve agent config for post-call pricing.
            _agent_cfg = cfg.agents.resolve("ingest")
            _is_local = _agent_cfg.is_local

            _routing_path = self._root / "ROUTING.md"
            agent = IngestAgent(
                provider=make_provider("ingest", cfg),
                store=self._store, search=self._search,
                log_writer=self._log, audit_db=self._audit,
                cache=self._cache, max_pages=cfg.ingest.max_pages_per_ingest,
                cache_version=cfg.cache.version,
                fetch_timeout=cfg.ingest.fetch_timeout_seconds,
                wiki_root=self._root,
                routing_path=_routing_path if _routing_path.exists() else None,
                cfg=cfg,
                allow_external_paths=cfg.server.allow_external_paths,
            )
            _bust = force if bust_cache is None else bust_cache
            result = await agent.run(source, force=force, bust_cache=_bust, refresh=refresh)
            result.cost_usd = estimate_cost(
                _agent_cfg.model,
                result.input_tokens,
                result.output_tokens,
                is_local=_is_local,
                cache_read_tokens=result.cache_read_tokens,
                cache_write_tokens=result.cache_write_tokens,
            )
            await self._audit.update_ingest_cost(source, result.cost_usd)
            await self._guard_ingest_cost(job_id, source, result.tokens_used, result.cost_usd)
            if max_results is not None and result.child_sources:
                result.child_sources = result.child_sources[:max_results]
            if _is_web_search and result.child_sources:
                await self._queue.update_progress(job_id, {
                    "phase": "found_urls",
                    "total": len(result.child_sources),
                })
            # Fan out web search child sources — batch insert in one transaction
            if result.child_sources:
                child_ids = await self._queue.enqueue_many(
                    "ingest",
                    [{"source": s, "force": False} for s in result.child_sources],
                    submitter=submitter,
                )
            else:
                child_ids = []

            job_result: dict = {
                "pages_created": result.pages_created,
                "pages_updated": result.pages_updated,
                "pages_flagged": result.pages_flagged,
                "pages_staged": result.pages_staged,
                "child_sources_enqueued": len(result.child_sources),
                "child_job_ids": child_ids,
                "tokens_used": result.tokens_used,
                "cost_usd": result.cost_usd,
            }
            if source_warnings:
                job_result["warnings"] = source_warnings
            if result.removed_sentences:
                job_result["removed_sentences"] = result.removed_sentences
            if result.skipped:
                await self._queue.skip(job_id, result.skip_reason or "skipped")
            else:
                await self._queue.complete(job_id, result=job_result)
                await self.wiki_changed()
                # Embed new and updated pages for vector search (no-op when off)
                self._search.schedule_embedding_sync()
                self._hooks.fire("on_ingest_complete", {
                    "event": "on_ingest_complete", "wiki": str(self._root),
                    "source": source,
                    "pages_created": result.pages_created,
                    "pages_updated": result.pages_updated,
                    "pages_flagged": result.pages_flagged,
                    "tokens_used": result.tokens_used,
                    "cost_usd": result.cost_usd,
                })
        except (NotImplementedError, FileNotFoundError, SsrfBlocked, ResponseTooLarge) as e:
            # Permanent failures — source is invalid or not permitted, retry can never help.
            # SsrfBlocked/ResponseTooLarge carry a generic message; their detail is already logged.
            await self._queue.fail_permanent(job_id, str(e))
        except EnvironmentError as e:
            # Provider binary not installed (ERR-PROV-003) — log cleanly, no traceback
            logging.getLogger(__name__).warning("%s", e)
            await self._queue.fail_permanent(job_id, str(e))
        except Exception as e:
            import httpx
            from synthadoc.errors import (
                DomainBlockedException, DailyQuotaExhaustedException,
                CodingToolQuotaExhaustedException, CodingToolPermanentError,
                ProviderConfigurationError, TlsConnectionError, TranscriptUnavailableError,
            )
            # Check for LLM rate limits (openai SDK used by Groq/Gemini, and Anthropic SDK)
            _status = getattr(e, "status_code", None) or getattr(
                getattr(e, "response", None), "status_code", None)
            if isinstance(e, DailyQuotaExhaustedException):
                # Daily quota exhaustion is permanent for the rest of the day —
                # permanently fail the job so the worker does NOT sleep-and-retry.
                logging.getLogger(__name__).error(
                    "Daily quota exhausted — permanently failing job %s "
                    "(quota resets at midnight UTC)", job_id
                )
                await self._queue.fail_permanent(job_id, str(e))
            elif isinstance(e, ProviderConfigurationError):
                # Misconfiguration (e.g. DeepSeek thinking not disabled) — retrying will
                # never help; surface the actionable message immediately.
                logging.getLogger(__name__).error(
                    "Provider misconfiguration — permanently failing job %s: %s", job_id, e
                )
                await self._queue.fail_permanent(job_id, str(e))
            elif isinstance(e, CodingToolPermanentError):
                # Wrong model type, invalid key, model not found — retrying will never help.
                logging.getLogger(__name__).error(
                    "Coding tool permanent error — permanently failing job %s: %s", job_id, e
                )
                await self._queue.fail_permanent(job_id, str(e))
                # Do NOT raise: worker should drain the queue, not loop every 60 s.
            elif isinstance(e, CodingToolQuotaExhaustedException):
                logging.getLogger(__name__).error(
                    "Coding tool quota exhausted — permanently failing job %s", job_id
                )
                await self._queue.fail_permanent(job_id, str(e))
                # Do NOT raise: letting the worker continue drains the pending
                # queue quickly rather than looping every 60 s.
            elif isinstance(e, SiteRateLimited):
                # The website, not the model: count the attempt and leave the queue moving.
                wait = int(min(max(e.retry_after or _SITE_WAIT_SECONDS, 1), _SITE_WAIT_LIMIT))
                logging.getLogger(__name__).warning("%s — job %s waits %ss", e, job_id, wait)
                await self._queue.fail(job_id, str(e), min_delay=wait)
            elif _status == 429:
                # Per-minute rate limit — requeue without burning a retry; worker will sleep
                logging.getLogger(__name__).warning(
                    "LLM rate limit for job %s — requeued without retry penalty", job_id
                )
                await self._queue.requeue(job_id, f"rate_limit: {e}")
                raise
            elif isinstance(e, DomainBlockedException):
                await self._auto_block_domain(e)
                await self._queue.skip(
                    job_id, f"{e}. Future URLs from this domain will be skipped.")
            elif isinstance(e, (TlsConnectionError, TranscriptUnavailableError)):
                # Retrying cannot fix it, and the site has not refused us, so no auto-block.
                logging.getLogger(__name__).warning("%s", e)
                await self._queue.skip(job_id, str(e))
            elif isinstance(e, (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.PoolTimeout,
                                   httpx.ConnectError, httpx.ReadError,
                                   httpx.RemoteProtocolError)):
                # Transient network error (timeout, connection refused, dropped, protocol) — retry with backoff.
                _job = await self._queue.get_job(job_id)
                _retries_so_far = (_job.retries if _job else 0) + 1
                _outcome = "dead — retry budget exhausted" if _retries_so_far >= self._queue._max_retries else f"will retry (attempt {_retries_so_far}/{self._queue._max_retries})"
                logging.getLogger(__name__).warning(
                    "URL fetch failed for job %s (%s: %s) — %s", job_id, source,
                    type(e).__name__, _outcome,
                )
                await self._queue.fail(job_id, f"{type(e).__name__}: {source}")
            elif isinstance(e, httpx.HTTPStatusError):
                status = e.response.status_code
                if 400 <= status < 500:
                    # Permanent client error (404, 410, 451, etc.) — skip, no retry, no traceback.
                    logging.getLogger(__name__).warning(
                        "HTTP %s fetching %s — skipping job %s", status, source, job_id
                    )
                    await self._queue.skip(job_id, f"HTTP {status}: {source}")
                else:
                    # 5xx server error — transient, retry with backoff, no traceback.
                    logging.getLogger(__name__).warning(
                        "HTTP %s fetching %s — will retry job %s", status, source, job_id
                    )
                    await self._queue.fail(job_id, f"HTTP {status}: {source}")
            else:
                await self._queue.fail(job_id, str(e))
                raise

    async def refresh_overview(self) -> None:
        """Regenerate wiki/overview.md using the current wiki pages.

        Called as a FastAPI BackgroundTask when the candidates folder becomes
        empty (after the last promote or discard), so the overview reflects
        all newly promoted pages without blocking the HTTP response.
        """
        from synthadoc.agents.ingest_agent import _regenerate_overview
        _cfg_path = self._root / ".synthadoc" / "config.toml"
        cfg = load_config(project_config=_cfg_path) if _cfg_path.exists() else self._cfg
        provider = make_provider("ingest", cfg)
        wiki_dir = self._root / "wiki"
        try:
            await _regenerate_overview(wiki_dir, provider)
            logger.info("overview: regenerated wiki/overview.md after candidate promotion")
        except Exception:
            logger.exception("overview: failed to regenerate wiki/overview.md")

    async def route_promoted_pages(self, slugs: list[str]) -> None:
        """Give newly promoted pages a ROUTING.md branch, as a direct write does.

        Run as a background task after candidates are promoted. One model call for
        each page that no branch lists; none without a ROUTING.md that has branches.
        """
        from synthadoc.agents._routing import assign_branch, needs_branch
        routing_path = self._root / "ROUTING.md"
        try:
            waiting = [s for s in slugs if needs_branch(routing_path, s)]
            if not waiting:
                return
            _cfg_path = self._root / ".synthadoc" / "config.toml"
            cfg = load_config(project_config=_cfg_path) if _cfg_path.exists() else self._cfg
            provider = make_provider("ingest", cfg)
            added = False
            for slug in waiting:
                page = self._store.read_page(slug)
                if page is not None:
                    added |= await assign_branch(
                        provider, routing_path, slug, page.title, page.tags)
            if added:
                await self.wiki_changed()
        except Exception:
            logger.exception("routing: failed to assign branches after candidate promotion")

    async def link_promoted_pages(self, slugs: list[str]) -> None:
        """Cross-link just-promoted pages with their closest pages (no LLM call).

        Run as a background task after candidates are promoted. With staging on,
        every page of a batch is decided before any of them exists, so none of them
        links to another and lint reports them all as orphans.
        """
        ig = self._cfg.ingest
        if not ig.link_on_promote or not slugs:
            return
        import asyncio
        from synthadoc.agents.link_pass import link_promoted_pages
        try:
            async with self._link_pass_lock:
                result = await asyncio.to_thread(
                    link_promoted_pages, self._store, self._search, list(slugs),
                    max_per_page=ig.link_max_per_page)
            if result.pages_changed:
                await self.wiki_changed()
        except Exception:
            logger.exception("link pass: failed after candidate promotion")

    async def _pre_check_ingest_cost(
        self, job_id: str, source: str, cfg: "Config"
    ) -> bool:
        """Enforce the hard gate BEFORE any LLM call using a worst-case cost estimate.

        Estimate: max_source_chars // 4 input tokens, // 16 output tokens (~4 chars/token).
        Returns True if the job was permanently blocked — caller must return immediately.
        """
        _agent_cfg = cfg.agents.resolve("ingest")
        _is_local = _agent_cfg.is_local
        _pre_input = cfg.ingest.max_source_chars // 4
        _pre_output = _pre_input // 4
        _pre_cost = estimate_cost(_agent_cfg.model, _pre_input, _pre_output, is_local=_is_local)
        _pre_estimate = CostEstimate(
            tokens=_pre_input + _pre_output,
            cost_usd=_pre_cost,
            operation=f"pre-check:ingest:{source}",
        )
        try:
            self._cost.check(_pre_estimate, interactive=False)
            return False
        except CostGateError as e:
            logger.error("Ingest job %s blocked by pre-call cost check: %s", job_id, e)
            await self._audit.record_audit_event(
                job_id=job_id,
                event="cost_gate_exceeded",
                metadata={
                    "source": source,
                    "cost_usd": _pre_cost,
                    "hard_gate_usd": self._cfg.cost.hard_gate_usd,
                    "tokens": _pre_input + _pre_output,
                    "stage": "pre_call",
                },
            )
            await self._queue.fail_permanent(job_id, f"cost_gate_exceeded: {e}")
            return True

    async def _guard_ingest_cost(
        self, job_id: str, source: str, tokens: int, cost_usd: float
    ) -> None:
        """Emit a soft-cost warning if actual ingest cost exceeds soft_warn_usd.

        The hard gate is enforced pre-call via _pre_check_ingest_cost before any LLM spend.
        """
        if cost_usd >= self._cfg.cost.soft_warn_usd:
            logger.warning(
                "Ingest cost $%.4f exceeds soft_warn_usd $%.2f for job %s",
                cost_usd, self._cfg.cost.soft_warn_usd, job_id,
            )

    async def _auto_block_domain(self, exc: DomainBlockedException) -> None:
        """Persist a newly discovered blocked domain and record an audit event."""
        import json
        import logging
        from datetime import datetime, timezone

        blocked_path = self._root / ".synthadoc" / "blocked_domains.json"
        # Lock serializes concurrent ingest jobs so no two coroutines perform
        # the read-modify-write on blocked_domains.json simultaneously.
        async with self._block_domain_lock:
            try:
                existing: list = json.loads(blocked_path.read_text(encoding="utf-8")) \
                    if blocked_path.exists() else []
                if exc.domain not in existing:
                    existing.append(exc.domain)
                    atomic_write_text(blocked_path, json.dumps(existing, indent=2))
            except Exception as write_err:
                logging.getLogger(__name__).warning(
                    "Could not persist blocked domain %s: %s", exc.domain, write_err
                )

        try:
            await self._audit.record_audit_event(
                job_id="system",
                event="domain_auto_blocked",
                metadata={
                    "domain": exc.domain,
                    "url": exc.url,
                    "status_code": exc.status_code,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception:
            pass

    async def query(self, question: str, timeout_seconds: int = 60, *,
                    scopes: frozenset[str] = frozenset(), show_server_paths: bool = False,
                    owner: str):
        """*owner* is required, no default (step 8, 7b-2/review) — see query_stream's
        docstring for why."""
        import asyncio
        from synthadoc.agents.query_agent import QueryAgent
        _provider = _make_query_provider(self._cfg, timeout_seconds)
        _query_cfg = self._cfg.agents.resolve("query")
        result = await asyncio.wait_for(
            QueryAgent(
                provider=_provider,
                store=self._store, search=self._search,
                query_config=self._cfg.query,
                model=_query_cfg.model,
                gap_score_threshold=self._cfg.query.gap_score_threshold,
                orchestrator=self,
                max_tokens=self._cfg.agents.query_max_tokens,
                scopes=scopes,
                owner=owner,
                show_server_paths=show_server_paths,
            ).run(question),
            timeout=timeout_seconds if timeout_seconds > 0 else None,
        )
        cost_usd = estimate_cost(
            _query_cfg.model,
            result.input_tokens,
            result.output_tokens,
            is_local=_query_cfg.is_local,
            cache_read_tokens=result.cache_read_tokens,
            cache_write_tokens=result.cache_write_tokens,
        )
        await self._audit.record_query(
            question=question,
            sub_questions_count=result.sub_questions_count or 1,
            tokens=result.tokens_used,
            cost_usd=cost_usd,
        )
        self._log.log_query(
            question=question,
            sub_questions=len(result.citations) or 1,
            citations=result.citations,
            tokens=result.tokens_used,
            cost_usd=cost_usd,
        )
        return result

    async def query_stream(
        self, question: str, session_id: str | None = None,
        session_mode: str = "POWER_USER",
        history: list[dict] | None = None,
        timeout_seconds: int = 0,
        *,
        scopes: frozenset[str] = frozenset(),
        show_server_paths: bool = False,
        owner: str,
    ):
        """Async generator yielding SSE event dicts for streaming query response.

        *timeout_seconds* is the caller's own outer deadline (e.g.
        http_server's asyncio.timeout_at around this whole generator) — see
        _make_query_provider for why the provider's HTTP client timeout must
        be raised to match it.

        *owner* is required, no default (step 8, 7b-2/review): a caller that forgets
        it should fail here, not with a stray TypeError deep inside chat once this
        reaches ActionAgent/the job queue.
        """
        from synthadoc.agents.query_agent import QueryAgent
        _provider = _make_query_provider(self._cfg, timeout_seconds)
        _routing_path = self._root / "ROUTING.md"
        _model = self._cfg.agents.resolve("query").model
        agent = QueryAgent(
            provider=_provider,
            store=self._store, search=self._search,
            query_config=self._cfg.query,
            model=_model,
            gap_score_threshold=self._cfg.query.gap_score_threshold,
            routing_path=_routing_path if _routing_path.exists() else None,
            orchestrator=self,
            max_tokens=self._cfg.agents.query_max_tokens,
            scopes=scopes,
            owner=owner,
            show_server_paths=show_server_paths,
        )
        async for evt in agent.run_stream(
            question, session_id=session_id, session_mode=session_mode,
            history=history or [],
        ):
            if evt.get("event") == "done":
                data = evt.get("data", {})
                sub_q_count = data.get("sub_questions_count", 1)
                _input_tok = data.get("input_tokens", 0)
                _output_tok = data.get("output_tokens", 0)
                _query_cfg = self._cfg.agents.resolve("query")
                cost_usd = estimate_cost(
                    _query_cfg.model, _input_tok, _output_tok,
                    is_local=_query_cfg.is_local,
                    cache_read_tokens=data.get("cache_read_tokens", 0),
                    cache_write_tokens=data.get("cache_write_tokens", 0),
                )
                await self._audit.record_query(
                    question=question,
                    sub_questions_count=sub_q_count,
                    tokens=_input_tok + _output_tok,
                    cost_usd=cost_usd,
                )
            yield evt

    async def lint(self, scope: str = "all", *, owner: str, auto_resolve: bool = False) -> str:
        """Enqueue a lint job. The server worker loop executes it.

        *owner* is the caller's ``Principal.subject`` (step 8) — required, no default.
        Reached only from chat and MCP (never an HTTP route directly).
        """
        return await self._queue.enqueue(
            "lint", {"scope": scope, "auto_resolve": auto_resolve}, submitter=owner)

    async def _run_scaffold(self, job_id: str, domain: str) -> None:
        from synthadoc.agents.scaffold_agent import ScaffoldAgent, preserve_user_zone
        import re as _re
        _WIKILINK_RE = _re.compile(r"\[\[([^\]|#]+?)(?:\|[^\]]*)?\]\]")
        try:
            wiki_dir = self._root / "wiki"
            from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
            protected_slugs = [
                p.stem for p in wiki_dir.glob("*.md")
                if p.stem not in LINT_SKIP_SLUGS
            ]
            from synthadoc.core.purpose import owner_scope_text
            _pp = self._root / "wiki" / "purpose.md"
            owner_scope = owner_scope_text(_pp.read_text(encoding="utf-8")) if _pp.exists() else ""
            result = await ScaffoldAgent(
                provider=make_provider("ingest", self._cfg),
                max_tokens=self._cfg.agents.scaffold_max_tokens,
            ).run(
                domain=domain,
                protected_slugs=protected_slugs or None,
                port=self._cfg.server.port,
                scope_text=owner_scope,
            )

            index_path = self._root / "wiki" / "index.md"
            existing = index_path.read_text(encoding="utf-8") if index_path.exists() else ""
            final_index = preserve_user_zone(existing, result.index_md)
            index_path.write_text(final_index, encoding="utf-8", newline="\n")
            for _filename, _content in (
                ("AGENTS.md", result.agents_md),
                ("CLAUDE.md", result.claude_md),
                ("GEMINI.md", result.gemini_md),
            ):
                (self._root / _filename).write_text(_content, encoding="utf-8", newline="\n")
            purpose_path = self._root / "wiki" / "purpose.md"
            existing_purpose = purpose_path.read_text(encoding="utf-8") if purpose_path.exists() else ""
            final_purpose = preserve_user_zone(existing_purpose, result.purpose_md)
            purpose_path.write_text(final_purpose, encoding="utf-8", newline="\n")

            # Scaffold rewrites index.md — regenerate ROUTING.md so routing stays in sync.
            routing_path = self._root / "ROUTING.md"
            routing_regenerated = False
            if routing_path.exists():
                from synthadoc.core.routing import RoutingIndex as _RoutingIndex
                from synthadoc.agents.scaffold_agent import _validate_routing_md
                _ri_new = _RoutingIndex.from_index_md(index_path)
                _ri_new.save(routing_path)
                _validate_routing_md(routing_path.read_text(encoding="utf-8"))
                routing_regenerated = True
                logger.info(
                    "scaffold: regenerated ROUTING.md (%d branches, %d slugs)",
                    len(_ri_new.branches),
                    sum(len(v) for v in _ri_new.branches.values()),
                )

            # Stamp categories from index.md section headings onto linked pages
            slug_cats: dict[str, list[str]] = {}
            current_section: str | None = None
            for line in result.index_md.splitlines():
                h2 = _re.match(r"^## (.+)", line)
                if h2:
                    current_section = h2.group(1).strip()
                    continue
                if current_section:
                    for m in _WIKILINK_RE.finditer(line):
                        slug = m.group(1).strip()
                        slug_cats.setdefault(slug, [])
                        if current_section not in slug_cats[slug]:
                            slug_cats[slug].append(current_section)
            categories_updated = 0
            for slug, cats in slug_cats.items():
                if slug not in LINT_SKIP_SLUGS and self._store.page_exists(slug):
                    self._store.set_page_categories(slug, cats)
                    categories_updated += 1

            await self._queue.complete(job_id, result={
                "domain": domain,
                "categories_updated": categories_updated,
                "routing_regenerated": routing_regenerated,
            })
        except Exception as e:
            if not await self._fail_or_permanent(job_id, e):
                raise

    async def _fail_or_permanent(self, job_id: str, exc: Exception) -> bool:
        """Permanently fail the job for quota errors; mark retryable for everything else.

        Returns True when the job was permanently failed (quota exhausted — caller must
        NOT re-raise). Returns False when the job was marked retryable — caller must
        re-raise so the worker loop records the original traceback.

        Bare ``raise`` in the caller's except block preserves the original traceback;
        ``raise exc`` inside this helper would truncate it, which is why we use a bool
        return instead of raising here.
        """
        from synthadoc.errors import (
            DailyQuotaExhaustedException, CodingToolQuotaExhaustedException,
            MissingApiKeyError, ProviderConfigurationError,
        )
        if isinstance(exc, (DailyQuotaExhaustedException, CodingToolQuotaExhaustedException,
                            MissingApiKeyError, ProviderConfigurationError)):
            await self._queue.fail_permanent(job_id, str(exc))
            return True
        await self._queue.fail(job_id, str(exc))
        return False

    async def _run_lint(self, job_id: str, scope: str = "all", slug: Optional[str] = None,
                        auto_resolve: bool = False,
                        adversarial: bool = True, lifecycle: bool = True,
                        check_url_availability: Optional[bool] = None,
                        keep_warnings: bool = False) -> None:
        from synthadoc.agents.lint_agent import LintAgent
        try:
            adv_provider = make_provider("adversarial", self._cfg) if adversarial else None
            if adversarial:
                if self._cfg.agents.adversarial is None:
                    logger.info(
                        "Adversarial pass: %s (default — tip: set [agents].adversarial in "
                        "config.toml to use a dedicated judge model)",
                        describe_provider(adv_provider),
                    )
                else:
                    logger.info(
                        "Adversarial pass: %s (dedicated judge)",
                        describe_provider(adv_provider),
                    )
            async def _progress(data: dict) -> None:
                await self._queue.update_progress(job_id, data)

            lint_provider = make_provider("lint", self._cfg)
            logger.info("lint %s — %s", scope, describe_provider(lint_provider))
            report = await LintAgent(
                provider=lint_provider,
                adversarial_provider=adv_provider,
                store=self._store, log_writer=self._log,
                confidence_threshold=self._cfg.cost.auto_resolve_confidence_threshold,
                audit_db=self._audit,
                adversarial_max_per_page=self._cfg.lint.adversarial_max_per_page,
                adversarial_concurrency=self._cfg.lint.adversarial_concurrency,
                wiki_root=self._root,
                cfg=self._cfg,
                progress_cb=_progress,
                search=self._search,
            ).run(scope=scope, slug=slug, auto_resolve=auto_resolve,
                  adversarial=adversarial, lifecycle=lifecycle,
                  check_url_availability=check_url_availability, job_id=job_id)
            # Lint can promote candidate pages and change lifecycle states;
            # bump epoch before completing the job so any immediate query
            # misses the cache rather than getting a stale answer.
            await self.wiki_changed()
            await self._queue.complete(job_id, result={
                "contradictions_found": report.contradictions_found,
                "contradictions_resolved": report.contradictions_resolved,
                "contradictions_unresolved": report.contradictions_unresolved,
                "orphans": report.orphan_slugs,
                "dangling_links_removed": report.dangling_links_removed,
                "adversarial_warnings": sum(len(w["warnings"]) for w in report.adversarial_warnings),
                "adversarial_demotions": report.adversarial_demotions,
                "adversarial_held": report.adversarial_held,
                "adversarial_gate_skipped_resolve": report.adversarial_gate_skipped_resolve,
                "tokens_used": report.tokens_used,
            })
            self._hooks.fire("on_lint_complete", {
                "event": "on_lint_complete", "wiki": str(self._root),
                "contradictions_found": report.contradictions_found,
                "orphans": report.orphan_slugs,
            })
        except Exception as e:
            if not await self._fail_or_permanent(job_id, e):
                raise

    async def _run_faithfulness(
        self,
        job_id: str,
        page_slug: "Optional[str]" = None,
        stale_only: bool = False,
    ) -> None:
        """Run the citation faithfulness audit as a background job.

        Iterates slugs one at a time, updating job progress after each page,
        then merges all results into the faithfulness cache and completes the job.
        """
        from synthadoc.agents.citation_faithfulness_agent import FaithfulnessAuditAgent
        from synthadoc.agents.faithfulness_cache import (
            read_cache,
            get_stale_slugs,
            merge_results_into_cache,
        )
        from synthadoc.storage.wiki import WikiStorage, LifecycleState
        from synthadoc.providers import make_provider

        wiki_root = self._root
        store = WikiStorage(wiki_root / "wiki")
        provider = make_provider("adversarial", self._cfg)
        faith_agent = FaithfulnessAuditAgent(provider, wiki_root, store, cfg=self._cfg)
        faith_cfg = self._cfg.agents.resolve("adversarial")
        if self._cfg.agents.adversarial is None:
            logger.info(
                "Faithfulness audit: %s/%s (default — tip: set [agents].adversarial in "
                "config.toml to use a dedicated judge model)",
                faith_cfg.provider, faith_cfg.model,
            )
        else:
            logger.info(
                "Faithfulness audit: %s/%s (dedicated judge)",
                faith_cfg.provider, faith_cfg.model,
            )

        try:
            # Determine the set of slugs to audit
            if stale_only:
                cache = read_cache(wiki_root)
                slugs = get_stale_slugs(cache.get("entries", {}), store)
                if page_slug:
                    slugs = [s for s in slugs if s == page_slug]
            elif page_slug:
                slugs = [page_slug] if store.read_page(page_slug) is not None else []
            else:
                slugs = [
                    s for s in store.all_slugs()
                    if (p := store.read_page(s)) is not None
                    and p.status == LifecycleState.ACTIVE
                ]

            total = len(slugs)
            await self._queue.update_progress(job_id, {
                "phase": "starting",
                "pages_total": total,
                "pages_checked": 0,
            })

            if total == 0:
                await self._queue.complete(job_id, result={
                    "pages_checked": 0,
                    "citations_checked": 0,
                    "message": "No pages to audit.",
                })
                return

            all_results: list = []
            for i, slug in enumerate(slugs):
                await self._queue.update_progress(job_id, {
                    "phase": "auditing",
                    "current_slug": slug,
                    "pages_checked": i,
                    "pages_total": total,
                })
                page_results = await faith_agent.run(page_slug=slug)
                all_results.extend(page_results)

            merge_results_into_cache(wiki_root, all_results, store, checked_slugs=slugs)

            await self._queue.complete(job_id, result={
                "pages_checked": total,
                "citations_checked": len(all_results),
            })
        except Exception as e:
            if not await self._fail_or_permanent(job_id, e):
                raise
