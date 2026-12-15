# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import os
from contextvars import ContextVar
from pathlib import Path

from synthadoc.auth.jobs import visible_jobs
from synthadoc.auth.keys import SCOPES
from synthadoc.auth.path_view import hide_server_paths
from synthadoc.auth.principal import principal_of
from synthadoc.auth.scope_map import TOOL_SCOPES
from synthadoc.core.queue import QueueFull
from synthadoc.security.redact import redact_text

# Whether the tool call now running may be told server paths. Set around each call, in the
# call's own task, from the message's own request.
_SHOW_PATHS: ContextVar[bool] = ContextVar("synthadoc_mcp_show_paths", default=True)

# Who is enqueueing a job from this tool call, and what they may see (step 8). Over HTTP,
# the caller's own subject/scopes; over stdio (no request — the local process, trusted like
# the CLI), the defaults below, which mean "every job, and local:local for anything enqueued".
_SUBMITTER: ContextVar[str] = ContextVar("synthadoc_mcp_submitter", default="local:local")
_SCOPES: ContextVar[frozenset[str]] = ContextVar("synthadoc_mcp_scopes", default=frozenset(SCOPES))


_EXPORTS_ONLY = ("output_path must be inside the wiki's exports/ folder. To write elsewhere, "
                 "run `synthadoc export --output` on the machine that hosts the wiki.")


def _under(path: Path, folder: Path) -> bool:
    """*path*, links resolved, is below *folder*."""
    real, base = Path(os.path.realpath(path)), Path(os.path.realpath(folder))
    return real != base and real.is_relative_to(base)


def _export_target(output_path: str, wiki_root: Path, *, folder: bool) -> Path | None:
    """Where an export may be written: below ``<wiki>/exports/`` (for a folder format, that
    folder itself too). A relative path is taken from there; ``exports/x`` means the same as
    ``x``. ``None`` when the path leads anywhere else."""
    exports = wiki_root / "exports"
    given = Path(output_path)
    if not given.is_absolute():
        if given.parts[:1] == ("exports",):
            given = Path(*given.parts[1:])
        given = exports / given
    real = Path(os.path.realpath(given))
    if _under(real, exports) or (folder and real == Path(os.path.realpath(exports))):
        return real
    return None


def create_mcp_server(orchestrator):
    """Create the FastMCP server bound to a shared Orchestrator singleton.

    The caller is responsible for calling orchestrator.init() before the
    first tool invocation arrives.
    """
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.exceptions import ToolError
    from synthadoc.core.queue import JobStatus
    from synthadoc.storage.wiki import LifecycleState, TriggerSource

    # ── Lifecycle states ─────────────────────────────────────────────────
    _VALID_STATES = LifecycleState.ALL          # single source of truth

    # ── Job status constants ─────────────────────────────────────────────
    # "running" is the user-facing alias for the internal IN_PROGRESS value.
    # _DISPLAY_STATUS: internal → display; _STATUS_MAP: display → internal.
    _DISPLAY_STATUS = {JobStatus.IN_PROGRESS.value: "running"}
    _STATUS_MAP = {v: k for k, v in _DISPLAY_STATUS.items()}
    _VALID_JOB_STATUS = {"all"} | {_DISPLAY_STATUS.get(j.value, j.value) for j in JobStatus}

    _root = getattr(orchestrator, "_root", None)
    _wiki_name = _root.name if isinstance(_root, Path) and _root.name else ""
    _server_name = f"synthadoc-{_wiki_name}" if _wiki_name else "synthadoc"

    class _ScopedFastMCP(FastMCP):
        """Every tool call passes through ``call_tool``, so the scope check lives there."""

        async def call_tool(self, name, arguments):
            try:
                request = self._mcp_server.request_context.request
            except LookupError:
                request = None
            show_paths = True
            submitter = _SUBMITTER.get()      # "local:local" unless set below
            scopes = _SCOPES.get()            # every scope unless set below
            # No HTTP request means stdio: the local process, trusted like the CLI. Over
            # HTTP the identity is the **sender's**, read from the message's own request.
            if request is not None:
                principal = principal_of(request.scope)
                needed = TOOL_SCOPES.get(name)
                if principal is None or needed is None or not principal.has_scope(needed):
                    raise ToolError("Not permitted")
                show_paths = principal.has_scope("admin")
                submitter = principal.subject
                scopes = principal.scopes
            show_paths_token = _SHOW_PATHS.set(show_paths)
            submitter_token = _SUBMITTER.set(submitter)
            scopes_token = _SCOPES.set(scopes)
            try:
                return await super().call_tool(name, arguments)
            finally:
                _SHOW_PATHS.reset(show_paths_token)
                _SUBMITTER.reset(submitter_token)
                _SCOPES.reset(scopes_token)

    # ``RequestGuard`` already runs in front of this mount and is the one Host check for the
    # whole server (loopback names, the configured proxy names, any name on a wide bind).
    # FastMCP's own stricter check would disagree with it: it answers 421 to every name but
    # loopback, even when the server is bound to every interface.
    from mcp.server.transport_security import TransportSecuritySettings
    mcp = _ScopedFastMCP(
        _server_name,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    @mcp.tool()
    async def synthadoc_ingest(
        source: str,
        max_results: int | None = None,
        max_source_chars: int | None = None,
    ) -> dict:
        """Ingest a source document or URL into the wiki.

        max_results: limit child jobs spawned by web search (e.g. 2 keeps the
        number of background jobs small during testing or quick imports).
        max_source_chars: override the configured per-source char limit for this
        ingest only (e.g. 128000 for large PDFs). Does not require a server restart.
        """
        if not source or not source.strip():
            return {"error": "source must not be empty"}
        try:
            job_id = await orchestrator.ingest(
                source, max_results=max_results, max_source_chars=max_source_chars,
                owner=_SUBMITTER.get(),
            )
        except QueueFull:
            return {"error": "queue is full, retry later"}
        return {"job_id": job_id, "source": source}

    @mcp.tool()
    async def synthadoc_export(
        format: str = "okf",
        output_path: str = "",
        status_filter: str = "all",
    ) -> dict:
        """Export the wiki to disk in a structured format.

        format: "okf" (Open Knowledge Format — folder of Markdown files),
                "llms.txt" (compact LLM-ready plain text),
                "llms-full.txt" (full content), "json", "graphml".
        output_path: directory (for okf) or file path (for other formats), inside the
                wiki's exports/ folder; a relative path is taken from there.
                Optional — if omitted, okf defaults to
                <wiki_root>/exports/<wiki_name>-okf-<date>/ and other formats
                return content inline in the response.
        status_filter: "all" (default) exports active+contradicted pages for OKF
                (the standard shareable subset — draft, stale, and archived are
                excluded). Pass a specific lifecycle state such as "archived" to
                export only pages in that state instead.
                System pages (index, dashboard, overview, purpose) are always
                excluded from every OKF export regardless of status_filter.

        OKF returns: {"format", "output_path",
                      "files_written": total files (wiki pages + index.md + log.md),
                      "pages": wiki page count only (excludes index.md and log.md)}
        Other formats with output_path: {"format", "output_path", "pages": N}
        Other formats without output_path: {"format", "content": str, "pages": N}
        """
        from datetime import date
        from synthadoc.core.export import ExportAgent, ExportOptions, EXPORT_FORMATS
        if format not in EXPORT_FORMATS:
            return {"error": f"unknown format {format!r}. Valid: {sorted(EXPORT_FORMATS)}"}

        target_path = None
        if output_path:
            target_path = _export_target(output_path, orchestrator._root, folder=format == "okf")
            if target_path is None:
                return {"error": _EXPORTS_ONLY}

        agent = ExportAgent(
            store=orchestrator._store,
            wiki_root=orchestrator._root,
            wiki_name=orchestrator._root.name,
            audit_db_path=orchestrator._root / ".synthadoc" / "audit.db",
            routing_path=orchestrator._root / "ROUTING.md",
        )
        opts = ExportOptions(format=format, status_filter=status_filter)
        content = await agent.run(opts)

        if format == "okf":
            if target_path is not None:
                out = target_path
            else:
                out = orchestrator._root / "exports" / f"{orchestrator._root.name}-okf-{date.today()}"
            # A link already inside the folder must not carry a file out of it.
            if not all(_under(out / rel_path, orchestrator._root / "exports") for rel_path in content):
                return {"error": _EXPORTS_ONLY}
            out.mkdir(parents=True, exist_ok=True)
            for rel_path, text in content.items():
                target = out / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            wiki_pages = sum(1 for k in content if k.startswith("wiki/"))
            return {"format": format, "output_path": str(out), "files_written": len(content), "pages": wiki_pages}

        # Non-OKF: run() already filtered pages and cached the count
        if agent.exportable_count is None:
            raise RuntimeError(
                f"ExportAgent.run() did not set exportable_count for format {format!r}"
            )
        page_count = agent.exportable_count

        if target_path is not None:
            out = target_path
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(content if isinstance(content, str) else str(content), encoding="utf-8")
            return {"format": format, "output_path": str(out), "pages": page_count}

        return {"format": format, "content": content, "pages": page_count}

    @mcp.tool()
    async def synthadoc_context(goal: str, token_budget: int = 10000) -> dict:
        """Build a token-budgeted context pack for a goal or question.

        Ranks and selects the most relevant page excerpts that fit within
        token_budget tokens (default: 10 000). Returns pages with slug, excerpt,
        relevance, confidence, and estimated token count, plus omitted slugs that
        exceeded the budget. Use this instead of search + multiple read_page calls
        when you need a curated, budget-aware set of excerpts for synthesis.

        To change the default permanently, set context_token_budget in config.toml:
            [query]
            context_token_budget = 20000
        """
        from synthadoc.agents.context_agent import ContextAgent
        from synthadoc.providers import make_provider
        budget = token_budget or orchestrator._cfg.query.context_token_budget
        agent = ContextAgent(
            provider=make_provider("query", orchestrator._cfg),
            store=orchestrator._store,
            search=orchestrator._search,
            token_budget=budget,
        )
        pack = await agent.run(goal, token_budget=budget)
        return pack.to_dict()

    @mcp.tool()
    async def synthadoc_lint(scope: str = "all") -> dict:
        """Enqueue a lint job (LLM analysis). Returns a job_id — poll with synthadoc_jobs.

        scope: "all" to lint the whole wiki, or a page slug to lint one page.
        Do NOT pass "report" here — use synthadoc_lint_report for a zero-cost status read.
        """
        if scope != "all" and orchestrator._store.read_page(scope) is None:
            return {"error": "page not found", "slug": scope}
        try:
            job_id = await orchestrator.lint(scope=scope, owner=_SUBMITTER.get())
        except QueueFull:
            return {"error": "queue is full, retry later"}
        return {"job_id": job_id, "scope": scope}

    @mcp.tool()
    async def synthadoc_lint_report() -> dict:
        """Read the current lint state: contradicted pages, orphans, adversarial warnings.

        Zero cost — reads wiki files directly, no LLM call, no job enqueued.
        Use this to check wiki health. Use synthadoc_lint to run a fresh analysis.
        """
        from synthadoc.agents.lint_agent import read_current_lint_state
        state = read_current_lint_state(orchestrator._store)
        adv_count = sum(len(p["warnings"]) for p in state.adv_pages)
        return {
            "contradicted": state.contradicted,
            "held_by_adversarial_check": state.held,
            "orphans": state.orphans,
            "adversarial_warnings": adv_count,
            "adversarial_pages": [p["slug"] for p in state.adv_pages],
        }

    @mcp.tool()
    async def synthadoc_search(terms: str) -> dict:
        """Search the wiki (BM25 keyword search, plus semantic search when enabled).
        Returns page titles, slugs, and snippets, best match first.

        Each result includes three scores:
          rank_score        — the ordering key; higher = better match.
                              When semantic search is enabled this is a reciprocal
                              rank fusion of BM25 and embedding ranks, so a page
                              with a lower bm25_score can legitimately rank above
                              one with a higher bm25_score.
          bm25_score        — raw BM25 keyword score; 0.0 when the page was found
                              only by embedding search.
          semantic_similarity — embedding cosine similarity [0.0–1.0]; null when
                              semantic search is not enabled for this wiki.

        Use this to find relevant pages, then synthadoc_read_page to get full content.
        Synthesize the answer yourself — no LLM is called on the Synthadoc side.
        """
        results = await orchestrator._search.hybrid_search(terms.split(), top_n=10)
        return {
            "results": [
                {
                    "slug": r.slug,
                    "rank_score": r.rank_score,
                    "bm25_score": r.score,
                    "semantic_similarity": r.similarity,
                    "title": r.title,
                    "snippet": r.snippet,
                }
                for r in results
            ]
        }

    @mcp.tool()
    async def synthadoc_status() -> dict:
        """Get wiki status: page count, job queue summary, and lifecycle breakdown.

        Returns:
          wiki          — wiki name
          pages         — number of user content pages (excludes system scaffold pages)
          jobs_pending  — jobs waiting to run
          jobs_total    — all jobs ever recorded
          lifecycle     — page counts by state: active, draft, stale, contradicted, archived
                          (plus "held" for pages held by the adversarial gate, which are
                          not counted under contradicted, and "unlinted" for pages with no
                          lifecycle record yet); the counts add up to pages
        """
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS

        user_slugs = [s for s in orchestrator._store.list_pages() if s not in LINT_SKIP_SLUGS]

        jobs = await orchestrator.queue.list_jobs()
        jobs = visible_jobs(jobs, submitter=_SUBMITTER.get(), scopes=_SCOPES.get())
        jobs_pending = sum(1 for j in jobs if j.status == JobStatus.PENDING)

        _live = lambda slug: slug not in LINT_SKIP_SLUGS and orchestrator._store.page_exists(slug)
        lifecycle: dict[str, int] = {
            "draft": 0, "active": 0, "contradicted": 0, "stale": 0, "archived": 0,
        }
        lifecycle.update(await orchestrator._audit.get_live_lifecycle_summary(_live))
        from synthadoc.agents.lint_agent import split_held_from_lifecycle_counts
        await split_held_from_lifecycle_counts(
            lifecycle, orchestrator._audit, orchestrator._store, _live)
        unlinted = len(user_slugs) - sum(lifecycle.values())
        if unlinted > 0:
            lifecycle["unlinted"] = unlinted

        return {
            "wiki": orchestrator._root.name,
            "pages": len(user_slugs),
            "jobs_pending": jobs_pending,
            "jobs_total": len(jobs),
            "lifecycle": lifecycle,
        }

    @mcp.tool()
    async def synthadoc_list_pages(status: str = "all") -> dict:
        """List all wiki pages with title, status, and type.

        status: filter by lifecycle state — "all" (default), "active", "draft",
        "contradicted", "stale", or "archived".
        Use synthadoc_read_page to get full content and sources for a specific page.
        """
        if status != "all" and status not in _VALID_STATES:
            return {"error": f"invalid status {status!r}. Valid: all, {', '.join(sorted(_VALID_STATES))}"}
        slugs = orchestrator._store.list_pages()
        pages = []
        for slug in slugs:
            page = orchestrator._store.read_page(slug)
            if page is None:
                continue
            if status != "all" and page.status != status:
                continue
            pages.append({
                "slug": slug,
                "title": page.title,
                "status": page.status,
                "type": page.type or "",
                "has_sources": bool(page.sources),
            })
        return {"pages": pages, "total": len(pages)}

    @mcp.tool()
    async def synthadoc_write_page(
        slug: str, content: str, title: str = "", reason: str = ""
    ) -> dict:
        """Update the content of an existing wiki page.

        Only updates content (and optionally title) — lifecycle state is unchanged.
        Use synthadoc_lifecycle to transition state after editing.
        Clears contradiction_note if present, since a manual edit implies resolution.

        reason: optional note describing why the edit was made. Recorded in the
                content snapshot so the change is visible in the Content Snapshots
                tab and can be rolled back from the Obsidian plugin.

        Returns the updated slug, title, status, and whether a snapshot was recorded.
        """
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
        if not content or not content.strip():
            return {"error": "content must not be empty"}
        from datetime import date
        page = orchestrator._store.read_page(slug)
        if page is None:
            return {"error": "page not found", "slug": slug}
        page.content = content
        if title:
            page.title = title
        page.contradiction_note = None
        page.updated = date.today().isoformat()
        orchestrator._store.write_page(slug, page)
        await orchestrator.wiki_changed()
        await orchestrator._search.sync_embeddings()
        snapped = False
        if slug not in LINT_SKIP_SLUGS:
            snapped = await orchestrator._audit.snapshot_if_changed(
                slug, content, TriggerSource.MCP, reason or "content updated via MCP"
            )
        return {"slug": slug, "title": page.title, "status": page.status, "snapshot_recorded": snapped}

    @mcp.tool()
    async def synthadoc_read_page(slug: str) -> dict:
        """Read a wiki page by slug and return its full content and metadata."""
        page = orchestrator._store.read_page(slug)
        if page is None:
            return {"error": "page not found", "slug": slug}
        return {
            "slug": slug,
            "title": page.title,
            "content": page.content,
            "status": page.status,
            "type": page.type or "",
            "tags": page.tags,
            "lint_warnings": list(page.lint_warnings) if page.lint_warnings else [],
            "sources": [{"file": redact_text(s.file), "ingested": s.ingested}
                        for s in (page.sources or [])],
        }

    @mcp.tool()
    async def synthadoc_lifecycle(slug: str, to_state: str, reason: str, superseded_by: str = "") -> dict:
        """Transition a wiki page's lifecycle state.

        Valid to_state values: active, draft, stale, contradicted, archived.
        Only permitted transitions are accepted; invalid paths return an error dict.
        superseded_by (optional): slug of the page that replaces this one. Only valid
        when to_state='archived'; must name an existing page other than slug itself.
        """
        from datetime import datetime, timezone
        from synthadoc.storage.wiki import validate_lifecycle_transition
        if to_state not in _VALID_STATES:
            return {
                "error": (
                    f"invalid to_state {to_state!r}. "
                    f"Valid: {', '.join(sorted(_VALID_STATES))}"
                ),
                "cascade_links_removed_from": [],
            }
        page = orchestrator._store.read_page(slug)
        if page is None:
            return {"error": "page not found", "slug": slug, "cascade_links_removed_from": []}
        from_state = page.status
        err = validate_lifecycle_transition(from_state, to_state)
        if err:
            return {"error": err, "slug": slug, "from_state": from_state, "cascade_links_removed_from": []}
        if superseded_by:
            if to_state != LifecycleState.ARCHIVED:
                return {"error": "superseded_by is only valid when to_state='archived'",
                        "slug": slug, "from_state": from_state, "cascade_links_removed_from": []}
            if superseded_by == slug:
                return {"error": "superseded_by cannot reference the page itself",
                        "slug": slug, "from_state": from_state, "cascade_links_removed_from": []}
            try:
                superseded_by_exists = orchestrator._store.page_exists(superseded_by)
            except PermissionError:
                superseded_by_exists = False
            if not superseded_by_exists:
                return {"error": f"superseded_by target not found: {superseded_by}",
                        "slug": slug, "from_state": from_state, "cascade_links_removed_from": []}
        page.status = to_state
        if to_state == LifecycleState.ARCHIVED:
            if superseded_by:
                page.superseded_by = superseded_by
        else:
            page.superseded_by = None
        orchestrator._store.write_page(slug, page)
        await orchestrator._audit.set_page_state(slug, to_state, TriggerSource.MCP)
        await orchestrator._audit.record_lifecycle_event(
            slug, from_state, to_state, reason, TriggerSource.MCP,
            content_snapshot=page.content, force=True,
        )
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cascade_affected: list[str] = []
        if to_state == LifecycleState.ARCHIVED:
            from synthadoc.agents.lint_agent import cascade_archive
            cascade_affected = await cascade_archive(
                slug, orchestrator._store,
                audit_db=orchestrator._audit, trigger_source=TriggerSource.MCP,
            )
        # Bump epoch after cascade so all writes (primary page + cascade-archived
        # pages) are visible under the new epoch key.  sync_embeddings must run
        # after wiki_changed() so it sees the refreshed (invalidated) corpus.
        await orchestrator.wiki_changed()
        await orchestrator._search.sync_embeddings()
        return {
            "slug": slug,
            "from_state": from_state,
            "to_state": to_state,
            "reason": reason,
            "timestamp": ts,
            "cascade_links_removed_from": cascade_affected,
        }

    @mcp.tool()
    async def synthadoc_jobs(status: str = "all") -> dict:
        """List recent jobs, optionally filtered by status.

        Valid status values: all, pending, running, completed, failed, skipped, cancelled, dead.
        'running' maps to the internal 'in_progress' state.
        """
        if status not in _VALID_JOB_STATUS:
            return {"error": f"invalid status {status!r}. Valid: {', '.join(sorted(_VALID_JOB_STATUS))}"}

        queue_status: JobStatus | None = None
        if status != "all":
            mapped = _STATUS_MAP.get(status, status)
            try:
                queue_status = JobStatus(mapped)
            except ValueError:
                return {"error": f"internal: could not map {status!r} to a JobStatus value"}

        jobs = await orchestrator.queue.list_jobs(status=queue_status)
        jobs = visible_jobs(jobs, submitter=_SUBMITTER.get(), scopes=_SCOPES.get())
        result = []
        for j in jobs:
            raw_status = j.status.value if hasattr(j.status, "value") else str(j.status)
            entry: dict = {
                "id": j.id,
                "operation": j.operation,
                "status": _DISPLAY_STATUS.get(raw_status, raw_status),
                "created": str(j.created_at) if j.created_at else "",
                "submitter": j.submitter,
            }
            source = (j.payload or {}).get("source")
            if source:
                entry["source"] = redact_text(str(source))
            if j.error:
                entry["error"] = redact_text(j.error)
            result.append(entry)
        listing = {"jobs": result}
        if not _SHOW_PATHS.get():
            listing = hide_server_paths(listing, orchestrator._root)
        return listing

    # Prepend "Wiki: <name>." to every tool description so Claude can route
    # correctly when multiple Synthadoc servers are connected simultaneously.
    if _wiki_name:
        _prefix = f"Wiki: {_wiki_name}. "
        try:
            for _tool in mcp._tool_manager._tools.values():
                _tool.description = _prefix + (_tool.description or "")
        except AttributeError:
            logger.warning(
                "Could not inject wiki name into tool descriptions — "
                "FastMCP internal API changed; descriptions unchanged"
            )

    return mcp
