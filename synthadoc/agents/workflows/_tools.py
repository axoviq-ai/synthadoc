# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Shared tool functions for agentic workflow loops.

Each function is intended to be curried with ``functools.partial(tool_fn, ctx)``
so the loop runner can call ``fn(**tool_input)`` without knowing about the
WorkflowContext.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import os
import re
import time
from datetime import datetime, timezone

_log = logging.getLogger(__name__)
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from synthadoc.agents.workflows._base import WorkflowContext

from synthadoc.agents.content_health_fixes import (
    heading_mismatch_error,
    merge_duplicate_sections,
    text_loss_error,
)
from synthadoc.agents.workflows._rollback import restore_page_snapshot
from synthadoc.agents.lint_agent import (
    _citation_source_names,
    find_broken_citation_refs,
    find_broken_wikilink_refs,
)
from synthadoc.agents.scaffold_agent import scaffold_output_paths
from synthadoc.core.domain_guard import is_domain_blocked
from synthadoc.core.queue import JobStatus, QueueFull


def _rescan_content_health(
    page: "WikiPage", slug: str, thin_section_min_words: int
) -> None:  # type: ignore[name-defined]
    """Re-run the heuristic scanner and update page.content_health_issues in-place.

    Called after any workflow write so structural issues introduced by LLM
    rewrites are detected immediately rather than waiting for the next ingest.
    """
    from dataclasses import asdict
    from synthadoc.agents.content_health_scanner import scan_page
    page.content_health_issues = [
        asdict(i) for i in scan_page(slug, page.content or "", thin_section_min_words)
    ]

# Retry delays (seconds) when the job queue is temporarily unavailable.
# The first attempt uses 0 delay; subsequent attempts use these values.
_INGEST_RETRY_DELAYS: list[int] = [2, 4, 8]


class ToolStatus(str, Enum):
    """Tool-call result status codes returned by workflow tool functions.

    Distinct from :class:`~synthadoc.core.queue.JobStatus`, which represents
    the state of a queued background job.  These codes describe the *outcome
    of a single tool call* as seen by the LLM loop.

    Because this is a ``str`` mixin enum, members compare equal to their plain
    string values (``ToolStatus.SUCCESS == "success"`` is ``True``).  Return
    dicts therefore store plain string literals — transparent to LLM
    serialisation via ``str(result_dict)`` — while comparison sites use the
    typed members to eliminate magic strings.
    """
    SUCCESS = "success"
    FAILED  = "failed"
    TIMEOUT = "timeout"
    ERROR   = "error"


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------


def _find_raw_source_candidates(wiki_root: Path, slug: str) -> list[str]:
    """Return raw_sources/ files that may be relevant to *slug*.

    Files whose stem contains the slug (or vice-versa) sort first; the rest
    follow alphabetically.  Returns paths relative to *wiki_root*.
    """
    raw_dir = wiki_root / "raw_sources"
    if not raw_dir.is_dir():
        return []
    files = sorted(f for f in raw_dir.rglob("*") if f.is_file())
    slug_norm = slug.replace("-", "").replace("_", "").lower()

    def _rank(p: Path) -> tuple[int, str]:
        stem = p.stem.replace("-", "").replace("_", "").lower()
        match = slug_norm in stem or stem in slug_norm
        return (0 if match else 1, str(p))

    files.sort(key=_rank)
    return [f.relative_to(wiki_root).as_posix() for f in files]


def _resolve_source_path(wiki_root: Path, raw_file: str) -> str:
    """Resolve a source file path stored in page metadata to an absolute string.

    URLs (http/https) are returned as-is — they are re-ingested directly by the
    ingest agent.  Absolute local paths are returned as-is.  Relative paths
    (legacy format, e.g. ``"public-domain/foo.txt"``) are first tried directly
    under *wiki_root*; if that file doesn't exist the path is retried under
    ``wiki_root/raw_sources/``.
    """
    if raw_file.startswith(("http://", "https://")):
        return raw_file
    if os.path.isabs(raw_file):
        # Absolute path from original ingest — may no longer exist after a
        # backup/restore to a different location.  Fall back to the file's
        # basename under wiki_root/raw_sources/ so Strategy 3 re-ingest can
        # still find the source when the wiki root changed.
        if Path(raw_file).exists():
            return raw_file
        fallback = wiki_root / "raw_sources" / Path(raw_file).name
        if fallback.exists():
            return str(fallback)
        return raw_file  # return original; tool_ingest_source will report not-found
    candidate = wiki_root / raw_file
    if not candidate.exists():
        candidate = wiki_root / "raw_sources" / raw_file
    return str(candidate)


async def _resolve_stale_pages(ctx: "WorkflowContext") -> list[dict]:
    """Return stale page descriptors.

    Each dict has keys ``slug``, ``source_path`` (str or None), and
    ``stale_since`` (str).
    """
    assert ctx.audit_db is not None
    assert ctx.store is not None
    all_states = await ctx.audit_db.get_live_page_states(ctx.store.page_exists)
    stale = [p for p in all_states if p.get("state") == "stale"]
    result: list[dict] = []
    for p in stale:
        page = ctx.store.read_page(p["slug"])
        raw_file = page.sources[0].file if page and page.sources else None
        abs_path: str | None = (
            _resolve_source_path(ctx.wiki_root, raw_file) if raw_file is not None else None
        )
        # Return wiki-relative path so LLM-written confirm cards show readable names.
        # tool_ingest_source resolves relative paths back to absolute.
        source_path: str | None = None
        if abs_path is not None:
            try:
                source_path = Path(abs_path).relative_to(ctx.wiki_root).as_posix()
            except ValueError:
                source_path = Path(abs_path).name
        result.append(
            {
                "slug": p["slug"],
                "source_path": source_path,
                "stale_since": (p.get("updated_at") or "unknown")[:10],
            }
        )
    return result


# ---------------------------------------------------------------------------
# Public tool functions
# ---------------------------------------------------------------------------


async def tool_find_page_source(ctx: "WorkflowContext", slug: str) -> dict:
    """Look up the source file path for any wiki page by slug, regardless of lifecycle state.

    Returns::

        {"slug": str, "source_path": str}  — page found with a local source file
        {"error": str}                      — page not found or has no local source
    """
    assert ctx.store is not None
    page = ctx.store.read_page(slug)
    if page is None:
        return {"error": f"Page {slug!r} not found in this wiki"}
    raw_file = page.sources[0].file if page.sources else None
    if raw_file is None:
        candidates = _find_raw_source_candidates(ctx.wiki_root, slug)
        if candidates:
            return {
                "error": f"Page {slug!r} has no recorded source file",
                "candidates": candidates,
            }
        return {"error": f"Page {slug!r} has no local source file recorded"}
    abs_path = _resolve_source_path(ctx.wiki_root, raw_file)
    # Return wiki-relative path; tool_ingest_source resolves it back.
    try:
        source_path = Path(abs_path).relative_to(ctx.wiki_root).as_posix()
    except ValueError:
        source_path = Path(abs_path).name
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "find_page_source", "message": f"Found source for {slug}"},
    )
    return {"slug": slug, "source_path": source_path}


async def tool_find_stale_pages(ctx: "WorkflowContext") -> dict:
    """Return ``{"pages": [...]}`` or ``{"error": str, "pages": []}``."""
    try:
        pages = await _resolve_stale_pages(ctx)
        n = len(pages)
        label = f"Found {n} stale page{'s' if n != 1 else ''}" if pages else "No stale pages found"
        await ctx.send_sse_event("tool_progress", {"tool": "find_stale_pages", "message": label})
        return {"pages": pages}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "pages": []}


async def tool_ingest_source(ctx: "WorkflowContext", source_path: str) -> dict:
    """Enqueue an ingest job for *source_path*, wait for it to finish, and return the outcome.

    Accepts both local file paths and URLs (http/https).  For local paths the
    file must exist on disk; for URLs the ingest agent handles fetching directly.

    Returns::

        {"status": "success", "message": str}  — ingest completed successfully
        {"status": "failed",  "message": str}  — job reached a terminal failure state
        {"status": "timeout", "message": str}  — job did not complete within 300 s
        {"error": str}                          — validation error (bad path, file missing)
    """
    is_url = source_path.startswith(("http://", "https://"))

    if is_url:
        if is_domain_blocked(source_path, ctx.wiki_root):
            from urllib.parse import urlparse
            host = urlparse(source_path).netloc
            msg = f"Domain {host!r} is in the blocked-domains list — skipping re-ingest."
            await ctx.send_sse_event(
                "tool_progress",
                {"tool": "ingest_source", "message": f"SKIP {host}: domain blocked"},
            )
            return {"status": "skipped", "message": msg}
        label = source_path
    else:
        # Resolve relative paths (returned by find_stale_pages / find_page_source)
        # against wiki_root so the LLM can pass them through without modification.
        if not os.path.isabs(source_path):
            source_path = str(ctx.wiki_root / source_path)
        path = Path(source_path)
        if not path.exists():
            return {"error": f"File not found: {source_path!r}"}
        label = path.name

    await ctx.send_sse_event("tool_progress", {"tool": "ingest_source", "message": f"Re-ingesting: {label}"})

    # Enqueue.  force=True bypasses the dedup check so stale pages are always
    # re-ingested.  bust_cache=False lets the analysis/citation caches be used
    # when the source content is unchanged — the cache key is a content hash, so
    # genuinely changed sources still trigger fresh LLM analysis regardless.
    last_error: str | None = None
    job_id: str | None = None
    for delay in [0] + _INGEST_RETRY_DELAYS:
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            assert ctx.queue is not None
            job_id = await ctx.queue.enqueue(
                "ingest", {"source": source_path, "force": True, "bust_cache": False},
                submitter=ctx.submitter,
            )
            break
        except QueueFull as exc:
            # Retrying won't help within one tool call — the cap won't clear in
            # seconds — so fail immediately with a clear message instead of
            # burning through the retry delays first (review: William).
            return {"error": f"Queue is full for this submitter: {exc}"}
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)

    if job_id is None:
        return {"error": f"Failed to enqueue after retries: {last_error}"}

    # Poll until terminal so the caller gets the outcome in a single tool call.
    # Include job_id in the response so the caller can optionally verify via poll_job.
    result = await tool_poll_job(ctx, job_id, timeout_seconds=300, job_label=f"Ingest: {label}")
    result["job_id"] = job_id

    status = result.get("status", ToolStatus.FAILED)
    if status == ToolStatus.SUCCESS:
        await ctx.send_sse_event("tool_progress", {"tool": "ingest_source", "message": f"OK {label} re-ingested"})
    elif status == ToolStatus.TIMEOUT:
        await ctx.send_sse_event("tool_progress", {"tool": "ingest_source", "message": f"FAIL {label}: timed out"})
    else:
        await ctx.send_sse_event("tool_progress", {"tool": "ingest_source", "message": f"FAIL {label}: failed"})
    # Enforce run_lint as the mandatory next step after each ingest.
    # The loop only fires this when the LLM writes plain text (no tool call) — so
    # mid-sequence ingests (where the LLM correctly calls the next ingest_source)
    # are not affected.  This catches the failure mode where the LLM writes a
    # summary after the LAST ingest, skipping the mandatory run_lint step.
    result["_mandatory_next_tool"] = "run_lint"
    return result


async def tool_poll_job(
    ctx: "WorkflowContext",
    job_id: str,
    timeout_seconds: int = 240,
    job_label: str = "Job",
) -> dict:
    """Poll a job until it reaches a terminal state or the timeout expires.

    Returns::

        {"status": "success",  "message": str}  — job completed successfully
        {"status": "failed",   "message": str}  — job hit a terminal failure state
        {"status": "timeout",  "message": str}  — timed out before terminal state
    """
    start = time.monotonic()
    attempt = 0

    while True:
        elapsed = time.monotonic() - start
        if elapsed >= timeout_seconds:
            return {
                "status": "timeout",
                "message": f"Job {job_id} timed out after {int(elapsed)}s",
            }

        try:
            assert ctx.queue is not None
            job = await ctx.queue.get_job(job_id)
        except Exception as exc:  # noqa: BLE001
            return {"status": "failed", "message": f"Queue error for job {job_id}: {exc}"}

        if job is not None and job.status.is_terminal:
            if job.status == JobStatus.COMPLETED:
                return {
                    "status": ToolStatus.SUCCESS,
                    "message": f"Job {job_id} completed successfully",
                }
            detail = (job.error or "").strip()
            return {
                "status": "failed",
                "message": (
                    f"Job {job_id} ended with status {job.status.value!r}"
                    + (f": {detail}" if detail else "")
                ),
            }

        progress_msg = (job.progress or {}).get("message") if job else None
        sse_message = progress_msg if progress_msg else f"{job_label} running... ({int(elapsed)}s)"
        await ctx.send_sse_event(
            "tool_progress",
            {
                "tool": "poll_job",
                "job_id": job_id,
                "message": sse_message,
                "progress": job.progress if job else None,
            },
        )
        await asyncio.sleep(min(1 * (2**attempt), 30))
        attempt += 1


async def tool_run_lint(ctx: "WorkflowContext", scope: str = "all",
                        adversarial: bool = False) -> dict:
    """Enqueue a lint job, poll until it completes, and return the final status.

    Mirrors ``tool_ingest_source``: the caller gets a single blocking call
    rather than a job_id that needs a separate ``poll_job`` follow-up.

    The adversarial review is off unless asked for, to keep a closing lint cheap.
    Skipping it never removes existing warnings: only ``lint run --no-adversarial``
    does that.

    Returns::

        {"status": "success",  "message": str}  — lint completed
        {"status": "failed",   "message": str}  — lint hit a terminal failure
        {"status": "timeout",  "message": str}  — timed out (5 min limit)
        {"error": str}                           — failed to enqueue
    """
    await ctx.send_sse_event("tool_progress", {"tool": "run_lint", "message": "Running wiki lint check..."})
    try:
        assert ctx.queue is not None
        job_id = await ctx.queue.enqueue(
            "lint",
            {
                "scope": scope,
                "auto_resolve": False,
                "adversarial": adversarial,
                "keep_warnings": True,
                "lifecycle": True,
            },
            submitter=ctx.submitter,
        )
    except QueueFull as exc:
        return {"error": f"Queue is full for this submitter: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}

    return await tool_poll_job(ctx, job_id, timeout_seconds=600, job_label="Lint")


async def tool_get_lint_report(ctx: "WorkflowContext") -> dict:
    """Read the full lint state from the audit DB and page frontmatter.

    Returns::

        {
          "last_run": {
            "timestamp": str, "dangling_removed": int, "orphans": int,
            "contradictions_resolved": int, "contradictions_flagged": int
          },
          "contradicted_pages": [{"slug": str, "since": str, "unresolved_note": str | None}],
          "held_pages": [{"slug": str, "since": str, "warning_count": int}],
          "adversarial_warnings": [{"slug": str, "count": int}],
          "orphan_slugs": [str],
          "broken_citations": int,
          "broken_citation_pages": [{"slug": str, "count": int}],
          "thin_section_pages": [{"slug": str, "count": int, "sections": [str]}]
        }

    "last_run" is an empty dict if no lint run has been recorded yet.
    "unresolved_note" explains why a contradicted page is still unresolved
    (e.g. the adversarial gate blocked auto-resolve, or an auto-resolve
    attempt gave up) — None if it simply hasn't been through auto-resolve yet.
    "thin_section_pages" lists sections below the minimum length, each as the
    scanner's description (heading, word count and minimum); the
    content-health resolver cannot fix them (they need new prose).
    """
    from synthadoc.agents.lint_agent import is_adversarial_hold  # avoid circular import

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "get_lint_report", "message": "Reading lint report..."},
    )
    summary = await ctx.audit_db.get_last_lint_summary() if ctx.audit_db else None

    assert ctx.store is not None
    all_states = await ctx.audit_db.get_live_page_states(ctx.store.page_exists) \
        if ctx.audit_db else []
    contradicted = []
    held: list[dict] = []
    for p in all_states:
        if p.get("state") != "contradicted":
            continue
        slug = p["slug"]
        cpage = ctx.store.read_page(slug)
        if cpage and is_adversarial_hold(cpage.status, cpage.contradiction_note,
                                         bool(cpage.lint_warnings)):
            held.append({"slug": slug, "since": (p.get("updated_at") or "")[:10],
                         "warning_count": len(cpage.lint_warnings or [])})
            continue
        contradicted.append({
            "slug": slug,
            "since": (p.get("updated_at") or "")[:10],
            # Why it's still contradicted — e.g. the adversarial gate blocking
            # auto-resolve, or an LLM auto-resolve attempt that gave up.
            # None when the page simply hasn't been through auto-resolve yet.
            "unresolved_note": (cpage.unresolved_note if cpage else None) or None,
        })

    warned: list[dict] = []
    orphan_slugs: list[str] = []
    thin_pages: list[dict] = []
    if ctx.store:
        for slug in ctx.store.list_pages():
            page = ctx.store.read_page(slug)
            if page and page.lint_warnings:
                warned.append({"slug": slug, "count": len(page.lint_warnings)})
            if page and page.orphan:
                orphan_slugs.append(slug)
            thin = [i.get("description", "") for i in (page.content_health_issues if page else [])
                    if i.get("type") == "thin_section"]
            if thin:
                thin_pages.append({"slug": slug, "count": len(thin), "sections": thin})
        warned.sort(key=lambda x: x["count"], reverse=True)
        orphan_slugs.sort()

    # Citation issues — reuse find_broken_citation_refs (same function used by
    # tool_find_broken_citations in BrokenCitationResolverWorkflow).
    broken_cite_by_slug: dict[str, list[dict]] = {}
    if ctx.store and ctx.wiki_root:
        _extracted_dir = Path(ctx.wiki_root) / ".synthadoc" / "extracted"
        broken_cite_by_slug = find_broken_citation_refs(ctx.store, _extracted_dir)
    broken_citation_count = sum(len(v) for v in broken_cite_by_slug.values())

    return {
        "last_run": summary or {},
        "contradicted_pages": contradicted,
        "held_pages": held,
        "adversarial_warnings": warned,
        "orphan_slugs": orphan_slugs,
        "broken_citations": broken_citation_count,
        "broken_citation_pages": [
            {"slug": slug, "count": len(issues)}
            for slug, issues in sorted(broken_cite_by_slug.items())
        ],
        "thin_section_pages": thin_pages,
    }


async def tool_get_page_states(ctx: "WorkflowContext", slugs: list[str]) -> dict:
    """Return the current lifecycle state of one or more wiki pages by slug.

    Returns::

        {"pages": [{"slug": str, "state": str}]}

    ``state`` is one of ``"active"``, ``"stale"``, ``"draft"``, ``"archived"``,
    or ``"unknown"`` if the page has no lifecycle record yet.
    """
    results: list[dict] = []
    for slug in slugs:
        try:
            assert ctx.audit_db is not None
            row = await ctx.audit_db.get_page_state(slug)
            state = row["state"] if row else "unknown"
        except Exception:  # noqa: BLE001
            state = "unknown"
        results.append({"slug": slug, "state": state})
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "get_page_states", "message": "Checking page states after re-ingest..."},
    )
    return {"pages": results}


# Extracts wikilink slug, excluding display text and anchors: [[slug]], [[slug|text]], [[slug#anchor]]
_WIKILINK_SCAN_RE = re.compile(r"\[\[([^\]|#]+?)(?:[|#][^\]]*)?\]\]")
# Matches every valid ^[...] citation marker shape (including malformed ones without line range)
_CITATION_MARKER_RE = re.compile(r"^\^\[[^\]]*\]$")

# Captures slug + optional suffix (|display or #anchor) for targeted replacement
_WIKILINK_REPLACE_RE = re.compile(r"\[\[([^\]|#]+?)((?:[|#][^\]]*))?\]\]")


def _normalize_slug(raw: str) -> str:
    return raw.strip().lower().replace(" ", "-")


def _apply_single_fix(content: str, old_ref: str, new_ref: str | None) -> tuple[str, int]:
    """Replace all [[old_ref]] occurrences with [[new_ref]] or plain display text.

    Returns (updated_content, number_of_replacements).
    """
    changes = 0

    def _replacer(m: re.Match) -> str:
        nonlocal changes
        if _normalize_slug(m.group(1)) != old_ref:
            return m.group(0)
        suffix = m.group(2) or ""
        changes += 1
        if new_ref:
            return f"[[{new_ref}{suffix}]]"
        # Remove link — keep display text if present, else the raw slug text
        if suffix.startswith("|"):
            return suffix[1:]
        return m.group(1).strip()

    return _WIKILINK_REPLACE_RE.sub(_replacer, content), changes


async def tool_find_broken_wikilinks(
    ctx: "WorkflowContext",
    page_slug: str | None = None,
) -> dict:
    """Scan wiki pages for ``[[slug]]`` references that resolve to no existing page.

    If *page_slug* is given, only that one page is scanned (single-page mode).
    Otherwise all active pages are scanned.

    Stale, draft, and archived pages are excluded from the scan — they must be
    promoted to active first to be included.

    Uses ``difflib.get_close_matches`` (stdlib) to suggest fuzzy corrections.

    Returns::

        {
          "pages":        [{"slug": str, "broken_links": [{"ref": str, "suggestion": str|null}]}],
          "scanned":      int,   # number of pages scanned
          "total_broken": int,   # total broken link references found
        }
    """
    assert ctx.audit_db is not None
    assert ctx.store is not None
    all_states = await ctx.audit_db.get_live_page_states(ctx.store.page_exists)
    active_slugs: set[str] = {p["slug"] for p in all_states if p.get("state") == "active"}
    all_slugs: list[str] = ctx.store.all_slugs()
    all_slug_set: set[str] = set(all_slugs)

    # Single-page mode: restrict to the requested slug (must be active).
    if page_slug is not None:
        scan_slugs: set[str] = {page_slug} if page_slug in active_slugs else set()
        scope_label = f"page '{page_slug}'"
    else:
        scan_slugs = active_slugs
        scope_label = f"{len(active_slugs)} active page{'s' if len(active_slugs) != 1 else ''}"

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "find_broken_wikilinks",
         "message": f"Scanning {scope_label} for broken wikilinks..."},
    )

    # Build page_texts for the pages in scope so find_broken_wikilink_refs can
    # work as a pure function (no store access inside).
    page_texts: dict[str, str] = {}
    page_title: str | None = None   # populated in single-page mode for use in LLM summary
    for slug in sorted(scan_slugs):
        page = ctx.store.read_page(slug)
        if not page or not page.content:
            continue
        if page_slug is not None:
            page_title = page.title or None   # surface display title for summary
        page_texts[slug] = page.content

    # Delegate detection to the shared pure function (reused by /lifecycle/status).
    broken_by_slug = find_broken_wikilink_refs(page_texts, all_slug_set)

    # Enrich with fuzzy suggestions for display in the confirm message.
    pages_with_issues: list[dict] = []
    total_broken = 0
    for slug in sorted(broken_by_slug):
        enriched: list[dict] = []
        for dead_ref in broken_by_slug[slug]:
            matches = difflib.get_close_matches(dead_ref, all_slugs, n=1, cutoff=0.72)
            enriched.append({"ref": dead_ref, "suggestion": matches[0] if matches else None})
        pages_with_issues.append({"slug": slug, "broken_links": enriched})
        total_broken += len(enriched)

    n_pages = len(pages_with_issues)
    if n_pages:
        msg = (
            f"Found {total_broken} broken wikilink{'s' if total_broken != 1 else ''} "
            f"across {n_pages} page{'s' if n_pages != 1 else ''}"
        )
    else:
        msg = f"No broken wikilinks found on {scope_label}"

    await ctx.send_sse_event("tool_progress", {"tool": "find_broken_wikilinks", "message": msg})
    result: dict = {
        "has_issues": total_broken > 0,
        "pages": pages_with_issues,
        "scanned": len(scan_slugs),
        "total_broken": total_broken,
    }
    if page_slug is not None:
        result["page_title"] = page_title   # display title for use in single-page summary
    if total_broken > 0:
        # Structural enforcement signal: the loop reads this field and enforces a
        # confirm tool call if the LLM produces plain text instead of calling confirm.
        # Leaving it in the result also makes it visible to the LLM as an inline
        # instruction, providing a second layer of enforcement.
        result["_mandatory_next_tool"] = "confirm"
    return result


async def tool_find_broken_citations(
    ctx: "WorkflowContext",
    page_slug: str | None = None,
) -> dict:
    """Scan wiki pages for broken source citation markers.

    Returns a dict with keys: pages, total_issues, scanned.

    Active-page determination uses the store directly (frontmatter ``status:
    active``) rather than the audit DB, so this tool is consistent with
    ``GET /lifecycle/status`` which drives the pre-prompt chip.  The audit DB
    is not the right filter here: pages can have ``status: active`` in their
    frontmatter without a corresponding audit-DB entry (e.g. wiki imports),
    and those pages would show a broken-citation chip but then appear clean
    to the workflow — a confusing mismatch.
    """
    extracted_dir = Path(ctx.wiki_root) / ".synthadoc" / "extracted"

    if page_slug is not None:
        # Single-page mode: check existence and active status via the store.
        assert ctx.store is not None
        page_check = ctx.store.read_page(page_slug)
        if page_check is not None and page_check.status == "active":
            scan_slugs: list[str] | None = [page_slug]
        else:
            scan_slugs = []
        scope_label = f"page '{page_slug}'"
    else:
        # Whole-wiki mode: scan only active pages for the interactive resolver.
        # find_broken_citation_refs scans all pages (no status filter), so we
        # pre-filter to active slugs here — consistent with GET /lifecycle/status
        # and the pre-prompt broken-citation chip.
        assert ctx.store is not None
        scan_slugs = [
            slug for slug in ctx.store.list_pages()
            if (p := ctx.store.read_page(slug)) is not None and p.status == "active"
        ]
        scope_label = "active pages"

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "find_broken_citations",
         "message": f"Scanning {scope_label} for broken citation markers..."},
    )

    if page_slug is not None and not scan_slugs:
        # Requested slug is inactive or doesn't exist — return empty immediately.
        broken_by_slug: dict[str, list[dict]] = {}
    else:
        broken_by_slug = find_broken_citation_refs(
            ctx.store, extracted_dir,
            slugs=scan_slugs,
        )

    pages_with_issues: list[dict] = []
    total_issues = 0
    for slug in sorted(broken_by_slug):
        page = ctx.store.read_page(slug)
        page_sources: list[str] = []
        if page and page.sources:
            for s in page.sources:
                page_sources.extend(sorted(_citation_source_names(s.file)))
        pages_with_issues.append({
            "slug": slug,
            "title": page.title if page else None,
            "issues": broken_by_slug[slug],
            "page_sources": page_sources,
        })
        total_issues += len(broken_by_slug[slug])

    n_pages = len(pages_with_issues)
    n_scanned = len(scan_slugs) if scan_slugs is not None else len(ctx.store.list_pages())
    if n_pages:
        msg = (
            f"Found {total_issues} broken citation{'s' if total_issues != 1 else ''} "
            f"across {n_pages} page{'s' if n_pages != 1 else ''}"
        )
    else:
        msg = f"No broken citations found on {scope_label}"

    await ctx.send_sse_event("tool_progress", {"tool": "find_broken_citations", "message": msg})
    # "clean" is a top-level boolean so the LLM can check a single field rather
    # than evaluating total_issues == 0, which some model versions misread.
    return {
        "clean": total_issues == 0,
        "total_issues": total_issues,
        "pages": pages_with_issues,
        "scanned": n_scanned,
    }


async def tool_apply_citation_fixes(
    ctx: "WorkflowContext",
    page_slug: str,
    fixes: list[dict],
) -> dict:
    """Apply citation marker patches to a single wiki page.

    Each entry in *fixes* is a dict with keys old_citation and new_citation.
    new_citation=None removes the marker; a string value replaces it.
    """
    assert ctx.store is not None
    page = ctx.store.read_page(page_slug)
    if page is None:
        return {"status": ToolStatus.ERROR, "error": f"Page {page_slug!r} not found", "changes": 0, "page": page_slug}

    content = page.content or ""
    total_changes = 0
    for fix in fixes:
        old_citation = fix.get("old_citation", "").strip()
        new_citation = fix.get("new_citation") or None  # empty string treated as removal
        if not old_citation:
            continue
        # Guard against a hallucinated or truncated value that would globally replace
        # arbitrary text. Skip any fix whose old_citation is not shaped like a citation marker.
        if not _CITATION_MARKER_RE.match(old_citation):
            continue
        if new_citation is not None:
            updated = content.replace(old_citation, new_citation)
        else:
            updated = content.replace(old_citation, "")
        if updated != content:
            total_changes += 1
            content = updated

    if total_changes == 0:
        return {"status": ToolStatus.SUCCESS, "changes": 0, "page": page_slug}

    page.content = content
    _rescan_content_health(page, page_slug, ctx.thin_section_min_words)
    with ctx.store.page_lock(page_slug):
        ctx.store.write_page(page_slug, page)

    n = total_changes
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "apply_citation_fixes",
         "message": f"{page_slug}: {n} citation{'s' if n != 1 else ''} fixed"},
    )
    return {"status": ToolStatus.SUCCESS, "changes": total_changes, "page": page_slug}


async def tool_apply_link_fixes(
    ctx: "WorkflowContext",
    page_slug: str,
    fixes: list[dict],
) -> dict:
    """Apply wikilink corrections to a single wiki page's content.

    Each entry in *fixes* is ``{"old_ref": str, "new_ref": str | null}``.
    ``new_ref=null`` removes the link entirely, keeping any display text.

    Writes directly to the wiki store (same path used by ``cascade_archive``).

    Returns::

        {"status": "success", "changes": int, "page": str}
        {"status": "error",   "error": str}
    """
    assert ctx.store is not None
    page = ctx.store.read_page(page_slug)
    if page is None:
        return {"status": ToolStatus.ERROR, "error": f"Page {page_slug!r} not found"}

    content = page.content
    total_changes = 0
    for fix in fixes:
        old_ref = fix.get("old_ref", "").strip()
        new_ref = fix.get("new_ref") or None  # treat empty string as None
        if not old_ref:
            continue
        content, n = _apply_single_fix(content, old_ref, new_ref)
        total_changes += n

    if total_changes == 0:
        return {"status": ToolStatus.SUCCESS, "changes": 0, "page": page_slug}

    page.content = content
    _rescan_content_health(page, page_slug, ctx.thin_section_min_words)
    with ctx.store.page_lock(page_slug):
        ctx.store.write_page(page_slug, page)

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "apply_link_fixes",
         "message": f"OK {page_slug}: {total_changes} link{'s' if total_changes != 1 else ''} fixed"},
    )
    return {"status": ToolStatus.SUCCESS, "changes": total_changes, "page": page_slug}


async def tool_get_scaffold_preview(ctx: "WorkflowContext") -> dict:
    """Return the domain and list of files that a scaffold run will overwrite.

    Reads the domain from the workflow context (set from wiki config at
    startup).  Lists every file the scaffold job unconditionally writes plus
    ``ROUTING.md`` when it already exists (it is regenerated, not created from
    scratch).

    Returns::

        {"domain": str, "files_to_overwrite": [str]}
    """
    domain = ctx.domain or "General"

    routing_exists = (ctx.wiki_root / "ROUTING.md").exists()
    files = [
        p.relative_to(ctx.wiki_root).as_posix()
        for p in scaffold_output_paths(ctx.wiki_root, include_routing=routing_exists)
    ]

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "get_scaffold_preview", "message": f"Domain: {domain!r}"},
    )
    return {"domain": domain, "files_to_overwrite": files}


async def tool_run_scaffold(ctx: "WorkflowContext", domain: str) -> dict:
    """Ask for confirmation then enqueue a scaffold job, wait for it to finish.

    Sends a ``confirm_request`` SSE to the client before enqueueing the job.
    If the user declines (or the 120-second timeout fires), returns a
    ``"cancelled"`` status without touching any files.

    Returns::

        {"status": "success", "domain": str, "categories_updated": int,
         "routing_regenerated": bool}
        {"status": "cancelled", "message": str}   — user declined or timeout
        {"status": "failed"|"timeout", "message": str}
        {"error": str}  — enqueue failed
    """
    # Build the list of files that will be overwritten so the confirm dialog
    # is informative (mirrors tool_get_scaffold_preview logic).
    routing_exists = (ctx.wiki_root / "ROUTING.md").exists()
    files = scaffold_output_paths(ctx.wiki_root, include_routing=routing_exists)
    # Use markdown list syntax so the confirm panel renders each file on its
    # own line (bare "• item\n" collapses to a single paragraph in markdown).
    # Show paths relative to wiki_root so the dialog shows readable short paths
    # (e.g. "wiki/index.md") instead of absolute filesystem paths.
    file_items = "\n".join(f"- {p.relative_to(ctx.wiki_root).as_posix()}" for p in files)
    confirm_message = (
        f"Scaffold will overwrite the following files for domain **{domain}**:\n\n"
        f"{file_items}\n\n"
        "User-written content above the `<!-- synthadoc:scaffold -->` marker "
        "in `index.md` and `purpose.md` is preserved."
    )

    confirm_result = await tool_confirm(
        ctx,
        message=confirm_message,
        yes_label="Run scaffold",
        no_label="Cancel",
    )
    if not confirm_result.get("confirmed"):
        return {"status": "cancelled", "message": "Scaffold cancelled by user."}

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "run_scaffold", "message": f"Running scaffold for '{domain}'..."},
    )
    try:
        assert ctx.queue is not None
        job_id = await ctx.queue.enqueue(
            "scaffold", {"domain": domain}, submitter=ctx.submitter)
    except QueueFull as exc:
        return {"error": f"Queue is full for this submitter: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}

    poll_result = await tool_poll_job(ctx, job_id, timeout_seconds=300, job_label="Scaffold")
    if poll_result.get("status") != ToolStatus.SUCCESS:
        return poll_result

    categories_updated = 0
    routing_regenerated = False
    try:
        job = await ctx.queue.get_job(job_id)
        if job and job.result:
            categories_updated = job.result.get("categories_updated", 0)
            routing_regenerated = bool(job.result.get("routing_regenerated", False))
    except Exception:  # noqa: BLE001
        pass

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "run_scaffold",
         "message": f"OK Scaffold complete - {categories_updated} page{'s' if categories_updated != 1 else ''} categorised"},
    )
    return {
        "status": ToolStatus.SUCCESS,
        "domain": domain,
        "categories_updated": categories_updated,
        "routing_regenerated": routing_regenerated,
    }


async def tool_scoped_confirm(
    ctx: "WorkflowContext",
    slug: str,
    apply_result: "ApplyResult",  # type: ignore[name-defined]
    current_body: str,
    rationale: str | None = None,
    allow_heading_mutation: bool = False,
) -> dict:
    """Send a ``scoped_edit_confirm`` SSE event and wait for the user to approve.

    Registers an :class:`asyncio.Event` gate in ``ctx.confirm_registry`` (same
    registry as :func:`tool_confirm`) keyed by ``ctx.run_id``.  The HTTP
    handler resolves the gate via ``POST /action/confirm-scoped``.

    Returns ``{"confirmed": bool, "final_body": str | None}``.  Times out with
    ``{"confirmed": False, "final_body": None}`` after 300 seconds.

    *apply_result* is the :class:`~synthadoc.agents.workflows.block_apply.ApplyResult`
    from the block-apply run.  On approval with ``mode="blocks"``, the function
    re-applies only the user-selected blocks to *current_body* and returns the
    resulting body.  On ``mode="page"``, the body the user typed is returned as-is.
    """
    from synthadoc.agents.workflows.block_apply import ApplyResult, apply_blocks  # noqa: F401

    _CONFIRM_TIMEOUT = 300.0

    # 1. Build blocks payload
    blocks_payload = [
        {
            "id": f"b{br.index}",
            "old_text": br.old_text,
            "new_text": br.new_text,
            "status": br.status,
            "rejection_reason": br.rejection_reason,
        }
        for br in apply_result.blocks
    ]

    # 2. Compute default_tab
    default_tab = "page" if apply_result.applied_count == 0 else "blocks"

    # 3. Compute header_message
    if apply_result.applied_count == 0:
        header_message = "No safe edits found — you can edit the page manually below."
    else:
        header_message = (
            f"{apply_result.applied_count} edit(s) ready · {apply_result.rejected_count} rejected"
        )

    # 4. Register gate
    gate = asyncio.Event()
    ctx.confirm_registry[ctx.run_id] = gate
    ctx.confirm_result_registry[ctx.run_id] = {} # type: ignore

    try:
        # 5. Send SSE
        payload: dict = {
            "session_id": ctx.session_id,
            "run_id": ctx.run_id,
            "page_slug": slug,
            "current_body": current_body,
            "accumulated_body": apply_result.accumulated_body,
            "blocks": blocks_payload,
            "default_tab": default_tab,
            "header_message": header_message,
            "timeout_seconds": int(_CONFIRM_TIMEOUT),
        }
        if rationale is not None:
            payload["rationale"] = rationale
        try:
            await ctx.send_sse_event("scoped_edit_confirm", payload)
        except Exception:  # noqa: BLE001
            _log.warning(
                "tool_scoped_confirm: failed to send SSE (session=%s run=%s)",
                ctx.session_id, ctx.run_id,
                exc_info=True,
            )
            return {"confirmed": False, "final_body": None, "mode": "blocks"}
        _log.info("tool_scoped_confirm: sent slug=%s (session=%s run=%s)", slug, ctx.session_id, ctx.run_id)

        # 6. Wait for gate
        try:
            await asyncio.wait_for(gate.wait(), timeout=_CONFIRM_TIMEOUT)
        except asyncio.TimeoutError:
            _log.info("tool_scoped_confirm: expired after %.0fs slug=%s (session=%s run=%s)", _CONFIRM_TIMEOUT, slug, ctx.session_id, ctx.run_id)
            return {"confirmed": False, "final_body": None, "mode": "blocks"}

        # 7. Read result
        res = ctx.confirm_result_registry.get(ctx.run_id, {})

        # Guard: a plain bool (from tool_confirm) must not be read as a scoped dict
        if not isinstance(res, dict):
            _log.error(
                "tool_scoped_confirm: unexpected non-dict result in registry for "
                "session=%s run=%s (type=%s) — treating as declined",
                ctx.session_id, ctx.run_id, type(res).__name__,
            )
            return {"confirmed": False, "final_body": None, "mode": "blocks"}

        # 8. If not confirmed
        if not res.get("confirmed"):
            _log.info("tool_scoped_confirm: declined slug=%s (session=%s run=%s)", slug, ctx.session_id, ctx.run_id)
            return {"confirmed": False, "final_body": None, "mode": "blocks"}

        # 9 / 10. Compute final_body
        mode = res.get("mode", "blocks")
        if mode == "page":
            final_body = res.get("page_body")
        else:
            # mode == "blocks": re-apply only the included block ids
            included_ids: set[str] = set(res.get("included_block_ids") or [])
            included_raw = [
                {"old_text": br.old_text, "new_text": br.new_text}
                for br in apply_result.blocks
                if f"b{br.index}" in included_ids
            ]
            re_result = apply_blocks(
                current_body, included_raw,
                allow_heading_mutation=allow_heading_mutation,
            )
            final_body = re_result.accumulated_body

        # 11. Return — include mode so callers can apply mode-specific validation
        _log.info("tool_scoped_confirm: approved mode=%s slug=%s (session=%s run=%s)", mode, slug, ctx.session_id, ctx.run_id)
        return {"confirmed": True, "final_body": final_body, "mode": mode}

    finally:
        # 12. Cleanup
        ctx.confirm_registry.pop(ctx.run_id, None)
        ctx.confirm_result_registry.pop(ctx.run_id, None)


def unified_diff_preview(slug: str, old: str, new: str, max_lines: int = 80) -> str:
    """Unified diff of a page's current vs proposed content, for a confirm card.

    Pass the result as ``tool_confirm(..., diff=...)``: the web UI renders it as a
    coloured diff viewer, so the user approves the real change rather than a
    description of it.
    """
    diff_lines = list(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=f"{slug} (current)", tofile=f"{slug} (proposed)", n=3,
    ))
    preview = "".join(diff_lines[:max_lines])
    if len(diff_lines) > max_lines:
        preview += f"\n... ({len(diff_lines) - max_lines} more lines not shown)"
    return preview


async def tool_confirm(
    ctx: "WorkflowContext",
    message: str,
    yes_label: str = "Yes",
    no_label: str = "No",
    *,
    diff: str | None = None,
) -> dict:
    """Send a confirmation request to the client and wait for the response.

    Registers an :class:`asyncio.Event` gate in ``ctx.confirm_registry`` keyed
    by ``ctx.run_id``.  The HTTP handler resolves the gate when the user
    responds.

    When *diff* is provided (a unified-diff string), it is included in the SSE
    payload so the web UI can render a syntax-highlighted diff viewer alongside
    the confirmation buttons rather than embedding raw diff text in *message*.

    Returns ``{"confirmed": bool}``.  Times out with ``{"confirmed": False}``
    after 300 seconds (5 minutes).

    The timeout value is included in the SSE payload (``timeout_seconds``) so
    the web-UI countdown timer stays synchronised with the server-side gate, and
    so the HTTP stream handler can pause its own outer timeout while the user is
    reading the diff.
    """
    _CONFIRM_TIMEOUT = 300.0
    gate = asyncio.Event()
    ctx.confirm_registry[ctx.run_id] = gate
    ctx.confirm_result_registry[ctx.run_id] = False
    try:
        payload: dict = {
            "session_id": ctx.session_id,
            "run_id": ctx.run_id,
            "message": message,
            "yes_label": yes_label,
            "no_label": no_label,
            "timeout_seconds": int(_CONFIRM_TIMEOUT),
        }
        if diff is not None:
            payload["diff"] = diff
        try:
            await ctx.send_sse_event("confirm_request", payload)
        except Exception:  # noqa: BLE001
            _log.warning("tool_confirm: failed to send confirm_request SSE (session=%s run=%s); treating as declined", ctx.session_id, ctx.run_id, exc_info=True)
            return {"confirmed": False}
        _log.info("tool_confirm: sent (session=%s run=%s)", ctx.session_id, ctx.run_id)
        try:
            await asyncio.wait_for(gate.wait(), timeout=_CONFIRM_TIMEOUT)
            raw_result = ctx.confirm_result_registry.get(ctx.run_id, False)
            # Explicit bool check: a scoped-confirm dict is truthy but must not
            # be mistaken for a plain confirmed=True from tool_confirm.
            confirmed = raw_result is True
            _log.info("tool_confirm: answered confirmed=%s (session=%s run=%s)", confirmed, ctx.session_id, ctx.run_id)
            return {"confirmed": confirmed}
        except asyncio.TimeoutError:
            _log.info("tool_confirm: expired after %.0fs (session=%s run=%s)", _CONFIRM_TIMEOUT, ctx.session_id, ctx.run_id)
            return {"confirmed": False}
    finally:
        ctx.confirm_registry.pop(ctx.run_id, None)
        ctx.confirm_result_registry.pop(ctx.run_id, None)


# ---------------------------------------------------------------------------
# Generic content and lifecycle tools (v1.3.0 framework extension)
# Usable by any workflow — not contradiction-resolver-specific.
# ---------------------------------------------------------------------------


async def tool_read_page_content(ctx: "WorkflowContext", slug: str) -> dict:
    """Return the full content and metadata for a single wiki page.

    Any workflow that needs to read a page before editing it should use this
    tool instead of accessing ctx.store directly.

    Returns::

        {"slug": str, "title": str, "content": str, "lint_warnings": list,
         "contradiction_note": str | None, "status": str}
        {"error": str}  — page not found
    """
    assert ctx.store is not None
    page = ctx.store.read_page(slug)
    if page is None:
        return {"error": f"Page not found: {slug!r}"}
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "read_page_content", "message": f"Reading page: {slug}"},
    )
    return {
        "slug": slug,
        "title": page.title or slug,
        "content": page.content or "",
        "lint_warnings": page.lint_warnings or [],
        "contradiction_note": page.contradiction_note,
        "status": page.status if page.status else "unknown",
    }


async def tool_deduplicate_page(ctx: "WorkflowContext", slug: str) -> dict:
    """Collapse repeated headings in a page using merge_duplicate_sections.

    Silently writes the deduplicated content when duplicates are found.  A
    snapshot is saved before the write so the change is rollback-safe.  Does
    NOT alter the page's lifecycle state — the caller must run lint and
    transition to active if the deduplication resolves all warnings.

    Returns::

        {"status": "deduplicated", "sections_merged": [...], "skipped": [...]}
        {"status": "no_duplicates"}
        {"error": str}  — page not found
    """
    store = getattr(ctx, "store", None)
    if store is None:
        return {"status": "no_duplicates"}
    page = store.read_page(slug)
    if page is None:
        return {"error": f"Page not found: {slug!r}"}

    content = page.content if isinstance(page.content, str) else ""
    result = merge_duplicate_sections(content)
    if not result.merged:
        return {"status": "no_duplicates"}

    await ctx.send_sse_event(
        "tool_progress",
        {
            "tool": "deduplicate_page",
            "message": (
                f"Deduplicating {slug}: merging {len(result.merged)} section(s): "
                + ", ".join(repr(h) for h in result.merged)
            ),
        },
    )
    if ctx.audit_db is not None:
        await ctx.audit_db.snapshot_if_changed(  # type: ignore[union-attr]
            slug, page.content, triggered_by="Strategy 0 — Deduplication",
            reason="pre-dedup snapshot",
        )
    page.content = result.content
    _rescan_content_health(page, slug, ctx.thin_section_min_words)
    with store.page_lock(slug):
        store.write_page(slug, page)
    if ctx.bump_epoch:
        ctx.bump_epoch()
    if ctx.invalidate_search:
        ctx.invalidate_search()
    return {
        "status": "deduplicated",
        "sections_merged": result.merged,
        "skipped": result.skipped,
    }


def _load_gate_threshold(wiki_root: Path) -> "int | None":
    """Load adversarial_gate_threshold from config.toml; return None if unavailable."""
    try:
        cfg_path = wiki_root / ".synthadoc" / "config.toml"
        if cfg_path.exists():
            from synthadoc.config import load_config
            cfg = load_config(project_config=cfg_path)
            return cfg.lint.adversarial_gate_threshold
    except Exception:  # noqa: BLE001
        pass
    return None


async def tool_run_scoped_lint(ctx: "WorkflowContext", slug: str) -> dict:
    """Re-lint a single page (adversarial + contradiction check only).

    Enqueues a ``scope="slug"`` lint job, waits for completion, then reads
    the page's updated state from the store.  Intended for fix-verify loops:
    run after applying a change to check whether the page now passes the gate.

    Returns::

        {"pass": bool, "warnings_count": int, "contradiction_note": str | None}
        {"pass": False, "error": str}  — enqueue or poll failure
    """
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "run_scoped_lint", "message": f"Re-linting {slug}..."},
    )
    try:
        assert ctx.queue is not None
        job_id = await ctx.queue.enqueue(
            "lint",
            {"scope": "slug", "slug": slug, "adversarial": True, "lifecycle": False},
            submitter=ctx.submitter,
        )
    except QueueFull as exc:
        return {"pass": False, "warnings_count": 0, "contradiction_note": None,
                "error": f"Queue is full for this submitter: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"pass": False, "warnings_count": 0, "contradiction_note": None,
                "error": str(exc)}

    # Use the same 300-second timeout as tool_run_lint (full-wiki pass).
    # Scoped lint runs the adversarial review agent on one page, which makes
    # 2-3 LLM calls.  With CLI providers (claude-code, opencode) each call
    # is a subprocess invocation that can take 30-60 s; 120 s was too short.
    poll_result = await tool_poll_job(
        ctx, job_id, timeout_seconds=300, job_label=f"Scoped lint: {slug}"
    )
    if poll_result.get("status") != ToolStatus.SUCCESS:
        return {"pass": False, "warnings_count": 0, "contradiction_note": None,
                "error": poll_result.get("message", "lint job did not succeed")}

    assert ctx.store is not None
    page = ctx.store.read_page(slug)
    if page is None:
        return {"pass": False, "warnings_count": 0, "contradiction_note": None,
                "error": "Page disappeared after lint"}

    warnings_count = len(page.lint_warnings or [])
    contradiction_note = page.contradiction_note
    threshold = _load_gate_threshold(ctx.wiki_root)
    gate_ok = threshold is None or threshold <= 0 or warnings_count < threshold
    passed = gate_ok and not contradiction_note

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "run_scoped_lint",
         "message": f"{'OK' if passed else 'FAIL'} {slug}: {'passed' if passed else 'failed'}"},
    )
    return {"pass": passed, "warnings_count": warnings_count,
            "contradiction_note": contradiction_note}


async def _resolve_fix_episode(
    page,
    slug: str,
    strategy_name: str,
    rationale: str,
    ctx: "WorkflowContext",
) -> tuple:
    """Return (snapshot_id, pre_fix_status, pre_fix_contradiction_note, pre_fix_lint_warnings).

    Chains onto the existing last_fix_record only when we are inside the SAME
    resolution episode (multi-strategy retry: strategy 1 wrote but failed lint →
    strategy 2 retries, both must roll back to the same pre-episode baseline).
    Any other existing record belongs to a prior episode and is ignored so that
    rollback always restores the content that was current when THIS episode started.
    """
    existing_record = page.last_fix_record
    same_episode = existing_record is not None and (
        page.contradiction_note is None
        or page.contradiction_note == existing_record.get("pre_fix_contradiction_note")
    )
    if same_episode:
        assert existing_record is not None
        return (
            existing_record.get("snapshot_id"),
            existing_record.get("pre_fix_status"),
            existing_record.get("pre_fix_contradiction_note"),
            existing_record.get("pre_fix_lint_warnings"),
        )
    await ctx.audit_db.snapshot_if_changed( # type: ignore
        slug, page.content, triggered_by=strategy_name, reason=rationale,
    )
    snapshots = await ctx.audit_db.list_page_snapshots(slug) # type: ignore
    snapshot_id = snapshots[0]["id"] if snapshots else None
    return snapshot_id, page.status, page.contradiction_note, page.lint_warnings


async def tool_propose_and_apply(
    ctx: "WorkflowContext",
    slug: str,
    new_content: str,
    strategy_name: str,
    rationale: str,
    target_slug: str | None = None,
) -> dict:
    """Show a unified diff to the user and write the page only if they approve.

    The diff is embedded in a ``confirm_request`` SSE message so both the web
    UI modal and the CLI terminal receive it.  Approval calls
    ``ctx.store.write_page``; rejection leaves the page unchanged.

    Does NOT alter the page's lifecycle state — callers must call
    ``tool_transition_lifecycle_state`` separately after lint passes.

    Before the confirm dialog, rejects (without ever showing the dialog) any
    rewrite that changes any heading (zero-tolerance — no ``issues_fixed``
    budget, unlike the content-health apply paths, since neither Strategy 1
    rewrites nor orphan-resolver wikilink insertion ever legitimately need to
    touch a heading).

    This enforces heading preservation ONLY — it deliberately does NOT enforce
    sentence preservation (``text_loss_error``).  The callers of this function
    exist to change prose: contradiction_resolver hedges or corrects false
    claims, and orphan_resolver rewrites a sentence to carry an inline
    wikilink.  Both legitimately alter existing sentences, so a verbatim
    sentence-survival check would reject their core use case.  Only the page's
    heading structure must never move; the human confirm dialog (with diff)
    is the safeguard for prose changes.

    The rejection message is deliberately neutral: it does not reference
    content-health-only tools (``dismiss_content_health_issues``) or forbid
    retrying, since contradiction_resolver's own multi-strategy retry may
    legitimately try a different rewrite.

    *target_slug* — optional. orphan_resolver passes the orphan's own slug
    here when *slug* is a different HOST page being edited to carry a new
    [[wikilink]] to it (orphan resolution never writes to the orphan page
    itself). Stored as ``resolves_slug`` in ``last_fix_record`` so
    ``tool_list_recent_fixes`` can say which orphan a host-page edit
    actually resolved, instead of showing an unexplained host-page slug.
    Leave unset for contradiction_resolver and any other caller that edits
    a page to fix itself.

    Returns::

        {"applied": bool, "diff_preview": str}
        {"applied": False, "diff_preview": "", "error": str}  — page not found,
            or the rewrite was rejected for changing a heading
    """
    assert ctx.store is not None
    page = ctx.store.read_page(slug)
    if page is None:
        return {"applied": False, "diff_preview": "",
                "error": f"Page not found: {slug!r}"}

    rejection = heading_mismatch_error(slug, page.content or "", new_content)
    if rejection:
        # heading_mismatch_error's own message is written for content-health
        # callers (it names dismiss_content_health_issues and says "do not
        # retry"); build a neutral one from its structured fields instead.
        return {
            "applied": False, "diff_preview": "",
            "error": (
                f"Rejected — nothing was written. This rewrite changes "
                f"{rejection.get('heading_changes', 'one or more')} heading(s) "
                f"unexpectedly; headings must be preserved exactly. Review manually."
            ),
        }

    diff_preview = unified_diff_preview(slug, page.content or "", new_content)

    confirm_message = (
        f"**Strategy:** {strategy_name}\n\n"
        f"**Rationale:** {rationale}\n\n"
        f"Apply changes to `{slug}`?"
    )
    result = await tool_confirm(
        ctx, message=confirm_message, yes_label="Apply", no_label="Skip",
        diff=diff_preview,
    )
    confirmed = result.get("confirmed", False)
    if confirmed:
        (
            snapshot_id, pre_fix_status,
            pre_fix_contradiction_note, pre_fix_lint_warnings,
        ) = await _resolve_fix_episode(page, slug, strategy_name, rationale, ctx)

        page.content = new_content
        # Clear the contradiction note so scoped lint can pass for source-conflict
        # pages.  tool_run_scoped_lint marks a page as failed if contradiction_note
        # is not None, regardless of content quality.  Applying approved new content
        # is the act of resolving the conflict, so the note must be cleared here.
        page.contradiction_note = None
        page.last_fix_record = {
            "slug": slug,
            "snapshot_id": snapshot_id,
            "snapshot_index_before": 1,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "strategy_name": strategy_name,
            "pre_fix_status": pre_fix_status,
            "pre_fix_lint_warnings": pre_fix_lint_warnings,
            "pre_fix_contradiction_note": pre_fix_contradiction_note,
            "resolves_slug": target_slug,
        }
        _rescan_content_health(page, slug, ctx.thin_section_min_words)
        with ctx.store.page_lock(slug):
            ctx.store.write_page(slug, page)
        # Invalidate the query cache and search index so the next query
        # reflects the new content.  Callers of this function (orphan_resolver
        # in particular) don't always follow up with
        # tool_transition_lifecycle_state, which is the only other place that
        # does this — without it here, a resolved orphan's new wikilink stays
        # invisible to search until an unrelated event triggers a reindex.
        # Both hooks are None in tests and CLI contexts that don't wire up
        # the orchestrator.
        if ctx.bump_epoch:
            ctx.bump_epoch()
        if ctx.invalidate_search:
            ctx.invalidate_search()
        await ctx.send_sse_event(
            "tool_progress",
            {"tool": "propose_and_apply", "message": f"OK Applied {strategy_name} to {slug}"},
        )
    return {"applied": confirmed, "diff_preview": diff_preview}


async def tool_propose_and_apply_blocks(
    ctx: "WorkflowContext",
    slug: str,
    blocks: list[dict],
    strategy_name: str,
    rationale: str,
) -> dict:
    """Apply a list of scoped edit blocks to a page, showing the ScopedConfirmCard.

    Each entry in *blocks* is ``{"old_text": "<verbatim text>", "new_text": "<replacement>"}``.
    Uses the block_apply engine to locate and replace each block in document order
    with safety guards (heading-mutation, sentence-loss, overlap).  Presents the
    result as a ``scoped_edit_confirm`` SSE card so the user can approve individual
    blocks or edit the full page body before committing.

    Intended for Strategy 1 (content rewrite) in contradiction_resolver where
    scoped edits are preferable to a full page body replacement.

    Returns the same shape as ``tool_propose_and_apply``::

        {"applied": bool, "diff_preview": str}
        {"applied": False, "diff_preview": "", "error": str}
    """
    from synthadoc.agents.workflows.block_apply import apply_blocks, describe_all_blocks_rejected

    assert ctx.store is not None
    page = ctx.store.read_page(slug)
    if page is None:
        return {"applied": False, "diff_preview": "", "error": f"Page not found: {slug!r}"}

    current_body = page.content or ""
    result = apply_blocks(current_body, blocks)

    # Safety check on the accumulated body — heading mutations are always rejected
    # before showing the confirm card so the user is never asked to approve a
    # structurally invalid rewrite.
    rejection = heading_mismatch_error(slug, current_body, result.accumulated_body)
    if rejection:
        return {
            "applied": False,
            "diff_preview": "",
            "error": (
                f"Rejected — nothing was written. This rewrite changes "
                f"{rejection.get('heading_changes', 'one or more')} heading(s) "
                f"unexpectedly; headings must be preserved exactly. Review manually."
            ),
        }

    # Auto-skip: when every proposed block was rejected, the full-page editor
    # that tool_scoped_confirm would show is confusing and unhelpful — tell the
    # LLM so it can move directly to Strategy 2 instead.
    reasons = describe_all_blocks_rejected(result, blocks)
    if reasons is not None:
        return {
            "status": "no_applicable_blocks",
            "applied": False,
            "diff_preview": "",
            "message": (
                f"None of the {len(blocks)} proposed block(s) matched the current "
                f"page content — Strategy 1 cannot apply block-level edits for "
                f"'{slug}'. Rejection reasons: {reasons}. "
                f"Please proceed to Strategy 2 (full-page rewrite)."
            ),
        }

    scoped_result = await tool_scoped_confirm(
        ctx, slug=slug, apply_result=result, current_body=current_body,
        rationale=strategy_name,
    )
    confirmed = scoped_result.get("confirmed", False)
    if not confirmed:
        return {"applied": False, "diff_preview": ""}

    final_body = scoped_result.get("final_body")
    mode = scoped_result.get("mode", "blocks")

    # Guard: page_body: null with mode="page" must not reach the write path
    if final_body is None:
        _log.error(
            "tool_propose_and_apply_blocks: page_body missing in scoped confirm "
            "result for slug=%s (mode=%s) — declining write",
            slug, mode,
        )
        return {"applied": False, "diff_preview": "", "error": "page_body missing"}

    # Page-mode: run the same structural validators as content-health apply to
    # guard against a manually edited body that damages headings or drops prose.
    if mode == "page":
        hm = heading_mismatch_error(slug, page.content or "", final_body)
        if hm:
            return {
                "applied": False,
                "diff_preview": "",
                "error": (
                    f"Rejected — page-mode body changes "
                    f"{hm.get('heading_changes', 'one or more')} heading(s); "
                    "headings must be preserved exactly. Review manually."
                ),
            }
        tl = text_loss_error(slug, page.content or "", final_body)
        if tl:
            return {
                "applied": False,
                "diff_preview": "",
                "error": (
                    "Rejected — page-mode body drops too many sentences from "
                    "current content. Review manually."
                ),
            }

    # Skip-all: if final body is identical to current content, do not write
    if final_body.strip() == (page.content or "").strip():
        return {"applied": False, "diff_preview": ""}

    (
        snapshot_id, pre_fix_status,
        pre_fix_contradiction_note, pre_fix_lint_warnings,
    ) = await _resolve_fix_episode(page, slug, strategy_name, rationale, ctx)

    diff_preview = unified_diff_preview(slug, current_body, final_body)

    page.content = final_body
    page.contradiction_note = None
    page.last_fix_record = {
        "slug": slug,
        "snapshot_id": snapshot_id,
        "snapshot_index_before": 1,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "strategy_name": strategy_name,
        "pre_fix_status": pre_fix_status,
        "pre_fix_lint_warnings": pre_fix_lint_warnings,
        "pre_fix_contradiction_note": pre_fix_contradiction_note,
    }
    _rescan_content_health(page, slug, ctx.thin_section_min_words)
    with ctx.store.page_lock(slug):
        ctx.store.write_page(slug, page)
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "propose_and_apply_blocks",
         "message": f"OK Applied {strategy_name} to {slug} "
                    f"({result.applied_count} block(s) applied, "
                    f"{result.rejected_count} rejected)"},
    )
    ret: dict = {"applied": True, "diff_preview": diff_preview}
    if result.rejected_count > 0:
        ret["rejected_blocks"] = [
            {
                "index": br.index + 1,
                "reason": br.rejection_reason or "no_match",
                "old_text_snippet": (br.old_text[:120] + "…") if len(br.old_text) > 120 else br.old_text,
            }
            for br in result.blocks
            if br.status == "rejected"
        ]
        ret["note"] = (
            f"{result.rejected_count} block(s) could not be applied — "
            "do not re-propose the same old_text values on retry; "
            "they do not appear verbatim in the current page content."
        )
    return ret


async def tool_rollback_last_fix(ctx: "WorkflowContext", slug: str) -> dict:
    """Roll back a page to before its last tool_propose_and_apply write.

    Reads page.last_fix_record (written by tool_propose_and_apply), delegates
    to restore_page_snapshot, then clears the record. Shared by
    contradiction_resolver and orphan_resolver — anything that writes through
    tool_propose_and_apply gets rollback for free.

    Also restores the page's pre-fix ``status``, ``contradiction_note``, and
    ``lint_warnings`` from the record, so rolling back a contradiction fix
    re-surfaces the dispute instead of leaving the old text marked active and
    unflagged. ``lint_warnings`` matters for gate-demoted pages, which carry
    their dispute there instead of in ``contradiction_note`` — it would
    otherwise still read as the fresh, now-passing result that step 4f's
    verify-lint call wrote after the fix, since that write happens outside
    tool_propose_and_apply entirely. Records written before these keys
    existed leave the corresponding field(s) untouched.
    """
    if ctx.store is None:
        return {"status": ToolStatus.ERROR, "error": "No store available"}
    page = ctx.store.read_page(slug)
    if page is None:
        return {"status": ToolStatus.ERROR, "error": f"Page '{slug}' not found"}
    if not page.last_fix_record:
        return {"status": ToolStatus.ERROR, "error": f"No prior fix recorded for '{slug}'"}

    record = page.last_fix_record
    result = await restore_page_snapshot(
        ctx, slug, record.get("snapshot_id"), record.get("snapshot_index_before", 1),
    )
    if result["status"] != ToolStatus.SUCCESS:
        return result

    page = ctx.store.read_page(slug)
    status_restored = False
    if "pre_fix_status" in record and record["pre_fix_status"] \
            and record["pre_fix_status"] != page.status:
        page.status = record["pre_fix_status"]
        status_restored = True
    if "pre_fix_contradiction_note" in record:
        page.contradiction_note = record["pre_fix_contradiction_note"]
    if "pre_fix_lint_warnings" in record:
        page.lint_warnings = record["pre_fix_lint_warnings"] or []
    page.last_fix_record = None
    ctx.store.write_page(slug, page)
    if status_restored:
        # Keep page_states (GET /lifecycle/pages) in step with the frontmatter,
        # as tool_transition_lifecycle_state does.  Best-effort, like there.
        # (Search was already invalidated inside restore_page_snapshot above —
        # this status-only change doesn't touch page.content, so it doesn't
        # need its own reindex.)
        try:
            assert ctx.audit_db is not None
            await ctx.audit_db.set_page_state(slug, page.status, "workflow")
        except Exception:  # noqa: BLE001
            pass
    return {
        "status": ToolStatus.SUCCESS,
        "slug": slug,
        "rolled_back_to_snapshot": result["resolved_index"],
        "message": (
            f"Rolled back '{slug}' to before {record.get('strategy_name', 'the last fix')} "
            f"(snapshot {result['resolved_index']})."
        ),
    }


async def tool_list_recent_fixes(ctx: "WorkflowContext") -> dict:
    """Return all pages that have a last_fix_record, sorted by timestamp desc.

    Shared by contradiction_resolver and orphan_resolver — any page whose last
    change went through tool_propose_and_apply shows up here if it hasn't been
    rolled back since.

    resolves_slug is non-None only for an orphan-resolver fix: slug is the
    HOST page that was edited (e.g. computing-history-timeline), never the
    orphan itself (e.g. microprocessor) — orphan resolution never writes to
    the orphan page. See tool_propose_and_apply's target_slug. #521
    """
    if ctx.store is None:
        return {"status": ToolStatus.ERROR, "fixes": []}
    fixes = []
    for slug in ctx.store.list_pages():
        page = ctx.store.read_page(slug)
        if page is not None and page.last_fix_record:
            record = page.last_fix_record
            fixes.append({
                "slug": slug,
                "title": page.title,
                "strategy_name": record.get("strategy_name", ""),
                "fixed_at": record.get("timestamp", ""),
                "snapshot_id": record.get("snapshot_id"),
                "snapshot_index_before": record.get("snapshot_index_before"),
                "resolves_slug": record.get("resolves_slug"),
            })
    fixes.sort(key=lambda r: r["fixed_at"], reverse=True)
    return {"fixes": fixes}


def format_recent_fix_line(fix: dict) -> str:
    """Render one tool_list_recent_fixes() entry as a CLI-path display line.

    Names the orphan a fix resolved (resolves_slug) alongside the host page
    that was actually edited — on its own, the host slug (e.g.
    computing-history-timeline) gives no hint it was an orphan-resolver fix
    or which orphan it resolved. Shared by orphan_resolver and
    contradiction_resolver's "list recent fixes" CLI-path text. #521
    """
    resolves = fix.get("resolves_slug")
    slug_part = f"{fix['slug']} (resolves orphan '{resolves}')" if resolves else fix["slug"]
    return f"- {slug_part}: {fix['strategy_name']} ({fix['fixed_at']})"


_VALID_STATES: frozenset[str] = frozenset(
    {"active", "draft", "stale", "contradicted", "archived"}
)


async def tool_transition_lifecycle_state(
    ctx: "WorkflowContext",
    slug: str,
    to_state: str,
    reason: str,
) -> dict:
    """Transition a page to a new lifecycle state and record an audit event.

    Validates both the target state name and the transition graph before
    writing — the same rules enforced by the HTTP endpoint and MCP server.
    Any workflow that moves pages between states should use this tool so the
    audit trail is always complete.

    LifecycleState in this codebase uses plain string constants (not an enum).
    Assigning page.status = to_state is correct; do NOT call LifecycleState(to_state).

    Returns::

        {"success": True, "from_state": str, "to_state": str}
        {"success": False, "error": str}
    """
    from synthadoc.storage.wiki import LifecycleState, validate_lifecycle_transition

    if to_state not in _VALID_STATES:
        return {
            "success": False,
            "error": f"Unknown lifecycle state {to_state!r}. Valid: {sorted(_VALID_STATES)}",
        }

    # Read the current state before acquiring the lock so we can return early
    # without holding it during validation.  The authoritative re-read happens
    # inside update_page, which holds the lock for the full read→modify→write
    # sequence and eliminates the TOCTOU window.
    assert ctx.store is not None
    pre_check = ctx.store.read_page(slug)
    if pre_check is None:
        return {"success": False, "error": f"Page not found: {slug!r}"}

    # Enforce the lifecycle state-machine graph — same rules as the HTTP endpoint
    # and MCP server.  Lint and ingest bypass this check intentionally (they write
    # via write_page() directly); this tool is user-driven and must not be more
    # permissive than the other user-facing surfaces.
    pre_state = pre_check.status if pre_check.status else "unknown"
    err = validate_lifecycle_transition(pre_state, to_state)
    if err:
        return {"success": False, "error": err}

    from_state: str = "unknown"

    def _apply(page) -> None:
        nonlocal from_state
        from_state = page.status if page.status else "unknown"
        # Re-validate inside the lock — state may have changed since pre_check.
        _err = validate_lifecycle_transition(from_state, to_state)
        if _err:
            raise ValueError(_err)
        page.status = to_state  # LifecycleState constants are plain strings
        if to_state == LifecycleState.ACTIVE:
            page.contradiction_note = None  # clear stale contradiction note on promotion

    try:
        page = ctx.store.update_page(slug, _apply)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}

    # Invalidate the query cache and search index so the next query reflects
    # the new lifecycle state.  Both hooks are None in tests and CLI contexts
    # that don't wire up the orchestrator.
    if ctx.bump_epoch:
        ctx.bump_epoch()
    if ctx.invalidate_search:
        ctx.invalidate_search()

    if ctx.audit_db:
        # Update page_states so GET /lifecycle/pages reflects the change immediately.
        # This is separate from the audit event — set_page_state owns the current-state
        # table; record_lifecycle_event owns the immutable event log.
        try:
            await ctx.audit_db.set_page_state(slug, to_state, "workflow")
        except Exception:  # noqa: BLE001
            pass  # DB failure must not abort the workflow
        try:
            await ctx.audit_db.record_lifecycle_event(
                slug, from_state, to_state, reason, "workflow",
                content_snapshot=page.content or None,
            )
        except Exception:  # noqa: BLE001
            pass  # audit failure must not abort the workflow

    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "transition_lifecycle_state",
         "message": f"OK {slug}: {from_state} -> {to_state}"},
    )
    return {"success": True, "from_state": from_state, "to_state": to_state}


async def tool_notify(ctx: "WorkflowContext", message: str, level: str = "info") -> dict:
    """Send a non-blocking notice SSE event to the user without ending the loop.

    Use this in place of plain-text output whenever you need to communicate
    a status update mid-workflow (e.g. escalation messages, skip notices).
    Unlike plain-text output, this tool call does NOT terminate the loop.

    level: "info" | "warning" | "error"  (for UI styling; "info" is the default)

    Returns: {"sent": True}
    """
    await ctx.send_sse_event("notice", {"text": message, "level": level})
    return {"sent": True}


async def tool_get_wiki_status(ctx: "WorkflowContext") -> dict:
    """Return a lifecycle state count for user-managed pages in the wiki.

    System pages (index, log, dashboard, purpose, overview) are excluded
    so the count matches what ``synthadoc status`` reports.

    Useful as a final ground-truth check at the end of a maintenance workflow.

    Returns::

        {"active": int, "draft": int, "stale": int,
         "contradicted": int, "archived": int}
    """
    from synthadoc.storage.wiki import SYSTEM_PAGE_SLUGS  # avoid top-level circular import

    counts: dict[str, int] = {
        "active": 0, "draft": 0, "stale": 0, "contradicted": 0, "archived": 0,
    }
    assert ctx.store is not None
    for slug in ctx.store.list_pages():
        if slug in SYSTEM_PAGE_SLUGS:
            continue
        page = ctx.store.read_page(slug)
        if page is None:
            continue
        key = page.status if page.status else "draft"
        if key in counts:
            counts[key] += 1
    await ctx.send_sse_event(
        "tool_progress",
        {"tool": "get_wiki_status",
         "message": (
             f"Wiki status: {counts['active']} active, "
             f"{counts['contradicted']} contradicted"
         )},
    )
    return counts
