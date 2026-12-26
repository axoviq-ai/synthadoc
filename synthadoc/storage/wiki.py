# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml
from filelock import FileLock

from synthadoc.utils import (atomic_write_text, confined_path, load_yaml, read_text_retry,
                             split_frontmatter, strip_control_chars)

_FRONTMATTER_FIELDS = ("title", "tags", "status", "confidence", "created", "updated", "sources", "orphan",
                       "categories", "aliases", "contradiction_note", "unresolved_note", "lint_warnings",
                       "type", "resource", "content_health_issues", "content_health_fix_record",
                       "last_fix_record")

# Slugs that are system/metadata pages managed by Synthadoc itself.
# These are excluded from page counts, search indexes, exports, lifecycle checks,
# and any other operation that should only touch user content pages.
SYSTEM_PAGE_SLUGS: frozenset[str] = frozenset(
    {"index", "log", "dashboard", "purpose", "overview"}
)


class LifecycleState:
    """Named constants for the 5-state lifecycle machine."""
    DRAFT        = "draft"
    ACTIVE       = "active"
    CONTRADICTED = "contradicted"
    STALE        = "stale"
    ARCHIVED     = "archived"
    ALL = frozenset({"draft", "active", "contradicted", "stale", "archived"})
    ORDERED = ("active", "draft", "stale", "contradicted", "archived")


# Permitted user-driven lifecycle transitions.
# Lint and ingest write status via write_page() directly and bypass this check.
ALLOWED_LIFECYCLE_TRANSITIONS: frozenset[tuple[str, str]] = frozenset({
    (LifecycleState.DRAFT,        LifecycleState.ACTIVE),        # publish
    (LifecycleState.DRAFT,        LifecycleState.ARCHIVED),      # abandon draft
    (LifecycleState.ACTIVE,       LifecycleState.CONTRADICTED),  # manually flag contradiction
    (LifecycleState.ACTIVE,       LifecycleState.STALE),         # mark outdated
    (LifecycleState.ACTIVE,       LifecycleState.ARCHIVED),      # retire
    (LifecycleState.STALE,        LifecycleState.DRAFT),         # revise
    (LifecycleState.STALE,        LifecycleState.ACTIVE),        # re-validate without revision
    (LifecycleState.STALE,        LifecycleState.ARCHIVED),      # archive stale
    (LifecycleState.CONTRADICTED, LifecycleState.DRAFT),         # revise contradiction
    (LifecycleState.CONTRADICTED, LifecycleState.ACTIVE),        # resolve and re-activate
    (LifecycleState.CONTRADICTED, LifecycleState.ARCHIVED),      # archive contradiction
    (LifecycleState.ARCHIVED,     LifecycleState.DRAFT),         # restore for revision
})


def validate_lifecycle_transition(from_state: str, to_state: str) -> str | None:
    """Return an error message if the transition is not permitted, else None.

    Same-state transitions are also rejected here; call sites should not
    duplicate that check.
    """
    if from_state == to_state:
        return f"Page is already in state '{from_state}'."
    if (from_state, to_state) not in ALLOWED_LIFECYCLE_TRANSITIONS:
        allowed = ", ".join(
            t for f, t in sorted(ALLOWED_LIFECYCLE_TRANSITIONS) if f == from_state
        ) or "none"
        return (
            f"Transition from '{from_state}' to '{to_state}' is not permitted. "
            f"Allowed from '{from_state}': {allowed}."
        )
    return None


def clear_stale_fix_record_on_fresh_contradiction(
    page: "WikiPage", from_state: str, to_state: str,
) -> None:
    """Clear page.last_fix_record when a page is freshly demoted to
    'contradicted' from 'active' or 'stale'.

    A fresh demotion starts a new resolution episode. last_fix_record is
    never cleared on promotion (it stays set so the user can roll back the
    episode that was just resolved) — so without this, a stale record from
    an earlier, already-resolved episode would still be here when the page
    is later re-demoted. A retry inside tool_propose_and_apply's chaining
    logic (_resolve_fix_episode) would then latch onto that stale record,
    making "roll back" reach past this new contradiction into the old,
    already-resolved one instead.

    Every path that can transition a page to CONTRADICTED must call this —
    currently the adversarial gate (lint_agent.py's _transition) and the
    manual POST /lifecycle/transition endpoint (http_server.py).
    """
    if to_state == LifecycleState.CONTRADICTED and from_state in (
        LifecycleState.ACTIVE, LifecycleState.STALE,
    ):
        page.last_fix_record = None


def is_url(path: str) -> bool:
    """Return True if path is an HTTP/HTTPS URL (not a local file reference)."""
    return path.startswith(("http://", "https://"))


def portable_source_path(source: str, wiki_root: "Path | None") -> str:
    """The form of *source* stored in page frontmatter.

    A local file inside the wiki is stored relative to the wiki root with forward
    slashes (``raw_sources/books/x.docx``), so a shared vault, repo or export does
    not reveal the OS user name or folder layout. URLs, sources outside the wiki
    root and anything unresolvable are returned unchanged. Readers resolve relative
    values against the wiki root (see ``_local_source_exists``).
    """
    if not source or wiki_root is None or is_url(source):
        return source
    p = Path(source)
    if not p.is_absolute():
        return source
    try:
        return p.resolve().relative_to(Path(wiki_root).resolve()).as_posix()
    except (ValueError, OSError):
        return source


class TriggerSource:
    """Constants for lifecycle event triggered_by field."""
    INGEST      = "ingest"
    LINT        = "lint"
    USER        = "user"
    MCP         = "mcp"
    MANUAL_EDIT = "manual_edit"


@dataclass
class SourceRef:
    file: str
    hash: str
    size: int
    ingested: str
    truncated: bool = False   # True when source exceeded max_source_chars at ingest time
    content_hash: str = ""    # URL sources: hash of the text, to tell whether it changed


@dataclass
class WikiPage:
    title: str
    tags: list[str]
    content: str
    status: str
    confidence: str
    sources: list[SourceRef]
    created: Optional[str] = None
    orphan: bool = False
    categories: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    contradiction_note: Optional[str] = None   # why this page was flagged during ingest
    unresolved_note: Optional[str] = None      # why auto-resolve could not fix it
    lint_warnings: list[dict] = field(default_factory=list)
    updated: Optional[str] = None               # ISO date of last re-ingest; absent on initial creation
    type: Optional[str] = None                 # OKF knowledge type: concept|person|technology|event|…
    resource: Optional[str] = None             # OKF primary source URL (URL sources only)
    content_health_issues: list[dict] = field(default_factory=list)
    content_health_fix_record: Optional[dict] = None
    last_fix_record: Optional[dict] = None
    superseded_by: Optional[str] = None        # OKF v0.3: slug of the page that replaces this one


def _sources_to_dicts(sources: list[SourceRef], root: Optional[Path] = None) -> list[dict]:
    result = []
    for s in sources:
        d = {"file": portable_source_path(s.file, root), "hash": s.hash, "size": s.size, "ingested": s.ingested}
        if s.truncated:
            d["truncated"] = True
        if s.content_hash:
            d["content_hash"] = s.content_hash
        result.append(d)
    return result


def _sources_from_dicts(raw: list, root: Optional[Path] = None) -> list[SourceRef]:
    result = []
    for item in (raw or []):
        if isinstance(item, dict):
            result.append(SourceRef(
                file=portable_source_path(item.get("file", ""), root),
                hash=item.get("hash", ""),
                size=item.get("size", 0),
                ingested=item.get("ingested", ""),
                truncated=bool(item.get("truncated", False)),
                content_hash=item.get("content_hash", ""),
            ))
    return result


class WikiStorage:
    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}
        self._locks_meta = threading.Lock()
        # slug -> (mtime_ns, size, is a draft), so polling only re-reads changed pages
        self._draft_cache: dict[str, tuple[int, int, bool]] = {}

    @staticmethod
    def _check_slug(slug: str) -> None:
        # A slug must name a single file directly under root — reject
        # embedded path separators up front. "sub/dir" would stay inside root but
        # still lets user-controlled input dictate filesystem shape (nested
        # dirs) the slug contract never promised. #CodeQL py/path-injection
        if "/" in slug or "\\" in slug:
            raise PermissionError(
                f"Slug {slug!r} contains a path separator and could place the page outside wiki root"
            )

    def _confined(self, filename: str) -> str:
        """The real path of *filename* in the wiki folder; it must be inside that folder.

        realpath (so a link that leads outside is followed), then one startswith test that must
        pass before a path is returned. This is the form CodeQL's py/path-injection query
        recognises as a sanitiser, and it is done here, where a slug becomes a path, so every
        read, write, exists() and lock file after it is covered. resolve()+relative_to() is not
        recognised, and neither is a test with a second way past it. The path returned is the
        real one, inside the real root.
        """
        try:
            return confined_path(os.path.join(str(self._root), filename), self._root)
        except PermissionError as exc:
            raise PermissionError(f"Path {filename!r} is outside wiki root {self._root}") from exc

    def _page_path(self, slug: str) -> Path:
        self._check_slug(slug)
        return Path(self._confined(f"{slug}.md"))

    def write_page(
        self,
        slug: str,
        page_or_content,
        frontmatter: Optional[dict] = None,
    ) -> None:
        if isinstance(page_or_content, WikiPage):
            page = page_or_content
            fm: dict = {
                "title": page.title,
                "tags": page.tags,
                "status": page.status,
                "confidence": page.confidence,
                "created": page.created,
                "sources": _sources_to_dicts(page.sources, self._root),
                "orphan": page.orphan,
            }
            if page.categories:
                fm["categories"] = page.categories
            fm["aliases"] = page.aliases  # always present so Obsidian Properties shows the field
            if page.contradiction_note:
                fm["contradiction_note"] = page.contradiction_note
            if page.unresolved_note:
                fm["unresolved_note"] = page.unresolved_note
            if page.lint_warnings:
                fm["lint_warnings"] = page.lint_warnings
            if page.updated:
                fm["updated"] = page.updated
            if page.type:
                fm["type"] = page.type
            if page.resource:
                fm["resource"] = page.resource
            if page.content_health_issues:
                fm["content_health_issues"] = page.content_health_issues
            if page.content_health_fix_record is not None:
                fm["content_health_fix_record"] = page.content_health_fix_record
            if page.last_fix_record is not None:
                fm["last_fix_record"] = page.last_fix_record
            if page.superseded_by:
                fm["superseded_by"] = page.superseded_by
            body = page.content
        else:
            fm = frontmatter or {}
            body = page_or_content

        yaml_str = yaml.dump(fm, default_flow_style=False, allow_unicode=True)
        text = f"---\n{yaml_str}---\n\n{strip_control_chars(body)}"
        target = self._page_path(slug)
        atomic_write_text(target, text)

    def read_page(self, slug: str) -> Optional[WikiPage]:
        target = self._page_path(slug)
        if not target.exists():
            return None

        # On Windows a page being replaced or moved into place at this instant cannot be opened
        # for a few milliseconds; wait it out, like the writer does for its own replace.
        raw = read_text_retry(target, self._root)

        # Parse frontmatter block
        fm: dict = {}
        body = raw
        split = split_frontmatter(raw)
        if split is not None:
            try:
                fm = load_yaml(split[0]) or {}
            except yaml.YAMLError:
                fm = {}
            if not isinstance(fm, dict):
                fm = {}
            body = split[1].lstrip("\n")

        sources = _sources_from_dicts(fm.get("sources", []), self._root)
        raw_cats = fm.get("categories", [])
        categories = raw_cats if isinstance(raw_cats, list) else [raw_cats] if raw_cats else []
        raw_aliases = fm.get("aliases", [])
        aliases = raw_aliases if isinstance(raw_aliases, list) else [raw_aliases] if raw_aliases else []
        lint_warnings_raw = fm.get("lint_warnings", [])
        lint_warnings = lint_warnings_raw if isinstance(lint_warnings_raw, list) else []
        return WikiPage(
            title=fm.get("title", ""),
            tags=fm.get("tags", []),
            content=body,
            status=fm.get("status", ""),
            confidence=fm.get("confidence", ""),
            sources=sources,
            created=fm.get("created"),
            orphan=bool(fm.get("orphan", False)),
            categories=categories,
            aliases=aliases,
            contradiction_note=fm.get("contradiction_note") or None,
            unresolved_note=fm.get("unresolved_note") or None,
            lint_warnings=lint_warnings,
            updated=fm.get("updated") or None,
            type=fm.get("type") or None,
            resource=fm.get("resource") or None,
            content_health_issues=fm.get("content_health_issues") or [],
            content_health_fix_record=fm.get("content_health_fix_record") or None,
            last_fix_record=fm.get("last_fix_record") or None,
            superseded_by=fm.get("superseded_by") or None,
        )

    def read_raw_text(self, slug: str) -> Optional[str]:
        """The page file's exact on-disk text (frontmatter and body, unparsed).

        Used by retract's masking path, which must never lose coverage of
        frontmatter fields that can carry a leaked value (e.g. ``resource``,
        ``lint_warnings[].claim``) and must never drop a frontmatter key this
        dataclass doesn't model, by rewriting only the masked substrings in
        place rather than reconstructing the file from parsed fields.
        """
        target = self._page_path(slug)
        if not target.exists():
            return None
        return read_text_retry(target, self._root)

    def write_raw_text(self, slug: str, text: str) -> None:
        """Write *text* verbatim as the page file's exact on-disk content. See read_raw_text."""
        target = self._page_path(slug)
        atomic_write_text(target, text)

    def page_exists(self, slug: str) -> bool:
        return self._page_path(slug).exists()

    def list_pages(self) -> list[str]:
        return [p.stem for p in self._root.glob("*.md")]

    def all_slugs(self) -> list[str]:
        """Return all page slugs, excluding wiki/candidates/ subdirectory."""
        return self.list_pages()

    def count_orphan_active_pages(self) -> int:
        """Count active pages that have orphan: true in frontmatter.

        Used by the /session endpoint to include orphan count in the health
        context passed to HintEngine, so the 'Run orphan resolver' chip
        surfaces when orphaned pages are present.

        NOTE: This performs a full file scan (one read + YAML parse per page).
        For wikis with hundreds of pages this adds measurable latency to every
        session creation. Future: track orphan count in the audit DB alongside
        stale/contradicted so the /session handler can use a single indexed query.
        """
        count = 0
        for slug in self.list_pages():
            page = self.read_page(slug)
            if page is not None and page.status == LifecycleState.ACTIVE and page.orphan:
                count += 1
        return count

    def count_draft_pages(self, skip: frozenset[str] = frozenset()) -> int:
        """Count pages in wiki/ whose status is draft. Staged pages in
        wiki/candidates/ are not included, nor are slugs in *skip*.

        The page's own status is what lint reads, so it is what counts here: a
        page promoted from candidates may have no lifecycle record yet.
        """
        count = 0
        for slug in self.list_pages():
            if slug in skip:
                continue
            try:
                stat = (self._root / f"{slug}.md").stat()
                seen = self._draft_cache.get(slug)
                if seen is None or seen[:2] != (stat.st_mtime_ns, stat.st_size):
                    page = self.read_page(slug)
                    seen = (stat.st_mtime_ns, stat.st_size,
                            page is not None and page.status == LifecycleState.DRAFT)
                    self._draft_cache[slug] = seen
            except OSError:
                continue                        # moved or deleted since the listing
            count += seen[2]
        return count

    def count_content_health_issues(self, exclude_types: frozenset[str] = frozenset()) -> int:
        """Return count of active pages with content_health_issues.

        Issues whose type is in *exclude_types* are ignored, e.g. the scanner's
        REPORT_ONLY_ISSUE_TYPES when counting pages the resolver can work on.
        """
        count = 0
        for slug in self.list_pages():
            page = self.read_page(slug)
            if (page is not None and page.status == LifecycleState.ACTIVE
                    and any(i.get("type") not in exclude_types for i in page.content_health_issues)):
                count += 1
        return count

    def append_to_index(self, slug: str, title: str) -> None:
        """Append a newly created page entry to wiki/index.md under 'Recently Added'.

        No-ops silently if index.md does not exist or if the slug is already
        referenced anywhere in the file (prevents duplicates after re-ingest).
        Also stamps categories: [Recently Added] on the page's own frontmatter.
        """
        index_path = self._root / "index.md"
        if not index_path.exists():
            return
        raw = index_path.read_text(encoding="utf-8")
        # Skip if this slug is already linked anywhere in the index
        if f"[[{slug}]]" in raw or f"[[{slug}|" in raw:
            return
        entry = f"- [[{slug}]] — {title}"
        if "## Recently Added" in raw:
            raw = raw.rstrip() + f"\n{entry}\n"
        else:
            raw = raw.rstrip() + f"\n\n## Recently Added\n{entry}\n"
        index_path.write_text(raw, encoding="utf-8", newline="\n")
        # Stamp the page itself so it's queryable by category
        self._add_category(slug, "Recently Added")

    def set_page_categories(self, slug: str, categories: list[str]) -> None:
        """Replace the categories list on a page's frontmatter (idempotent)."""
        page = self.read_page(slug)
        if page is None:
            return
        page.categories = categories
        with self.page_lock(slug):
            self.write_page(slug, page)

    def _add_category(self, slug: str, category: str) -> None:
        """Add a single category to a page without removing existing ones."""
        page = self.read_page(slug)
        if page is None:
            return
        if category not in page.categories:
            page.categories = page.categories + [category]
            with self.page_lock(slug):
                self.write_page(slug, page)

    def _get_thread_lock(self, slug: str) -> threading.Lock:
        with self._locks_meta:
            if slug not in self._locks:
                self._locks[slug] = threading.Lock()
            return self._locks[slug]

    def update_page(self, slug: str, fn) -> "WikiPage | None":
        """Atomically read, modify, and write a page under the page lock.

        ``fn`` receives the page object and mutates it in place.  The lock is
        held for the entire read → modify → write sequence, so concurrent
        writers in other threads or processes cannot interleave.

        Returns the updated page, or ``None`` if the page does not exist
        (``fn`` is not called in that case).

        Use this instead of a bare ``read_page`` / ``write_page`` pair whenever
        there is no ``await`` between the read and the write — it eliminates the
        TOCTOU window that a separate lock-only-on-write leaves open.
        """
        with self.page_lock(slug):
            page = self.read_page(slug)
            if page is None:  # pragma: no cover
                return None
            fn(page)
            self.write_page(slug, page)
            return page

    @contextmanager
    def page_lock(self, slug: str):
        """Exclusive access to one page, across threads and processes.

        Never ``await`` inside this block. The lock is a thread lock, so a task that
        awaits while holding it leaves it taken while the event loop runs other tasks,
        and the first one that asks for the same slug blocks the whole loop: a
        deadlock. Do awaited work (LLM calls, audit writes) before or after, and keep
        only the read, modify and write inside. ``tests/agents/test_page_lock_async_safety.py``
        fails the build when an ``await`` appears under it.
        """
        self._check_slug(slug)
        lock_file = self._confined(f".{slug}.lock")      # never a file outside the wiki folder
        lock = self._get_thread_lock(slug)
        file_lock = FileLock(lock_file)
        with lock:
            with file_lock:
                yield
