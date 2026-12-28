# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import asyncio
import hashlib
import json as _json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import networkx as nx
try:
    import community as community_louvain  # python-louvain
    _LOUVAIN_AVAILABLE = True
except ImportError:
    _LOUVAIN_AVAILABLE = False

from synthadoc.core.source_names import (
    URL_NAME_MAX, url_digest, url_sidecar_name, with_url_suffix,
)
from synthadoc.agents._base import BaseAgent
from synthadoc.agents.citations import CITATION_RE as _CITATION_BODY_RE
from synthadoc.agents.citations import MALFORMED_CITE_RE as _MALFORMED_CITE_RE
from synthadoc.providers.base import LLMProvider, Message
from synthadoc.storage.log import AuditDB, LogWriter
from synthadoc.storage.wiki import (
    WikiStorage, LifecycleState, is_url, TriggerSource, SYSTEM_PAGE_SLUGS,
    clear_stale_fix_record_on_fresh_contradiction,
)

import logging as _logging

if TYPE_CHECKING:
    from synthadoc.config import Config
    from synthadoc.storage.wiki import WikiPage

_log = _logging.getLogger(__name__)


@dataclass
class LintReport:
    contradictions_found: int = 0
    contradictions_resolved: int = 0
    contradictions_unresolved: list[dict] = field(default_factory=list)  # [{slug, reason}]
    orphan_slugs: list[str] = field(default_factory=list)
    dangling_links_removed: int = 0
    tokens_used: int = 0
    adversarial_warnings: list[dict] = field(default_factory=list)
    citation_issues: list[dict] = field(default_factory=list)
    lifecycle_promoted: int = 0
    lifecycle_stale: int = 0
    lifecycle_archived: int = 0
    lifecycle_synced: int = 0
    adversarial_demotions: int = 0
    # Slugs where auto-resolve was blocked by the adversarial gate. The reason
    # is written to page.unresolved_note (not duplicated here) so every report
    # surface that already reads unresolved_note picks it up for free.
    adversarial_gate_skipped_resolve: list[str] = field(default_factory=list)
    # Pages held in 'contradicted' by the adversarial gate alone: no source
    # conflict is recorded (no contradiction_note), so there is nothing for the
    # contradiction resolver to fix. Reported separately from contradictions.
    adversarial_held: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# A page the adversarial gate demoted to 'contradicted' carries a contradiction
# note starting with this prefix. It tells lint the page is held for its
# warnings, not for a source conflict, so it is not counted or resolved as a
# contradiction.
ADVERSARIAL_HOLD_NOTE_PREFIX = "adversarial gate:"


def is_adversarial_hold(status: str, contradiction_note: Optional[str],
                        has_warnings: bool) -> bool:
    """True when a 'contradicted' page is held by the adversarial gate alone.

    A page demoted by the gate carries the marker note. Pages demoted before the
    marker existed have no note at all but do have adversarial warnings, and a
    real source conflict always has a note from ingest, so "contradicted, no
    note, has warnings" is also a hold. Anything with its own note is a real
    contradiction.
    """
    if status != LifecycleState.CONTRADICTED:
        return False
    note = (contradiction_note or "").strip()
    if note.startswith(ADVERSARIAL_HOLD_NOTE_PREFIX):
        return True
    return not note and has_warnings


async def split_held_from_lifecycle_counts(counts: dict, audit, store, live) -> list[str]:
    """Move adversarial-hold pages from counts["contradicted"] into counts["held"].

    The audit database records a held page as lifecycle state 'contradicted', so
    every status view would otherwise report a contradiction that the lint report
    (rightly) does not. The total is unchanged. Returns the held slugs.
    """
    if not counts.get(LifecycleState.CONTRADICTED):
        return []
    held: list[str] = []
    for entry in await audit.get_live_page_states(live):
        if entry.get("state") != LifecycleState.CONTRADICTED:
            continue
        page = store.read_page(entry["slug"])
        if page and is_adversarial_hold(page.status, page.contradiction_note,
                                        bool(page.lint_warnings)):
            held.append(entry["slug"])
    if held:
        counts[LifecycleState.CONTRADICTED] -= len(held)
        counts["held"] = len(held)
    return held

_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
# Captures only the slug portion of a [[slug]], [[slug|display]], or [[slug#anchor]] link.
_WIKILINK_SLUG_RE = re.compile(r"\[\[([^\]|#]+?)(?:[|#][^\]]*)?\]\]")

_CITATION_MIN_WORDS = 50  # skip presence check on stub pages shorter than this

# Auto-generated / directory pages whose outbound links must NOT count as real
# references.  A page linked only from index/overview/dashboard is still an
# orphan in the content graph — it is not integrated into the knowledge network.
LINT_SKIP_SOURCE_SLUGS: frozenset[str] = frozenset(
    {"index", "overview", "log", "dashboard"}
)

# Pages never reported as orphans (root / auto-generated pages).
# Backward-compat alias — new code should import SYSTEM_PAGE_SLUGS from storage.wiki.
LINT_SKIP_SLUGS: frozenset[str] = SYSTEM_PAGE_SLUGS


# Matches a list item whose first significant content is a single wikilink,
# e.g. "- [[some-slug]] — description" or "* [[slug]]"
_LIST_LINK_RE = re.compile(r"^\s*[-*+]\s+\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")

# Extracts the 11-char video ID from any canonical YouTube URL form.
_YOUTUBE_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?v=|shorts/|live/|embed/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)

# Same character set allowed in sidecar filenames as url_sidecar_name.
_URL_NAME_SAFE_RE = re.compile(r"[^A-Za-z0-9.\-]+")


def _url_name_normalize(raw: str) -> str:
    """The older form of url_sidecar_name, which also collapsed runs of other characters."""
    return _URL_NAME_SAFE_RE.sub("-", raw).strip("-") or "url-source"


def _citation_source_names(file: str) -> set[str]:
    """Return all citation names a source may use, for backward-compatible lint checking.

    Ingest agent now uses the last two URL path segments for collision resistance
    (e.g. biography-dennis-ritchie instead of dennis-ritchie), but older pages
    were ingested with just the last segment.  Including both forms in the set
    ensures existing pages don't suddenly show broken_ref after the naming fix.
    For local files, return {Path(file).name}.
    YouTube URLs are a special case: the ingest agent renames the sidecar to
    "youtube-{video_id}" via suggested_slug, so SourceRef.file (the raw URL)
    must map to that same slug here.
    For all URL-based sources, names are normalized through _url_name_normalize
    to match the transformation applied by _url_sidecar_name (e.g. underscores
    in Wikipedia-style paths become hyphens).
    """
    if "://" not in file:
        return {Path(file).name}
    yt = _YOUTUBE_ID_RE.search(file)
    if yt:
        slug = re.sub(r"[^a-z0-9]+", "-", f"youtube-{yt.group(1)}".lower()).strip("-")
        return {slug}
    return _url_names(file, URL_NAME_MAX) | _with_suffixes({url_sidecar_name(file)}, file)


def _with_suffixes(names: set[str], url: str) -> set[str]:
    """A URL whose name was already taken cites it with a hash of its address."""
    return names | {with_url_suffix(name, url) for name in names}


def _url_names(file: str, limit: int | None) -> set[str]:
    """Names built from a URL's path, cut to *limit* characters when one is given."""
    bare = file.split("?")[0].rstrip("/")
    parts = [seg for seg in bare.split("/") if seg]
    segments = parts[2:] if len(parts) > 2 else parts[1:] if len(parts) > 1 else parts
    names: set[str] = set()
    if segments:
        names.add(_url_name_normalize(segments[-1])[:limit])                      # old 1-segment form
        if len(segments) >= 2:
            names.add(_url_name_normalize(f"{segments[-2]}-{segments[-1]}")[:limit])
    return _with_suffixes(names or {"url-source"}, file)


def _saved_name_for(cited: str, file: str, extracted_dir: Path) -> str | None:
    """The name *file*'s text is saved under, when *cited* is its name written out in full.

    Earlier versions of lint expected the full name, and the citation resolver wrote it.
    """
    if "://" not in file or _YOUTUBE_ID_RE.search(file) or cited not in _url_names(file, None):
        return None
    name = url_sidecar_name(file)
    owner = extracted_dir / f"{Path(name).stem}.owner"
    if owner.exists() and owner.read_text(encoding="utf-8") != url_digest(file):
        return with_url_suffix(name, file)
    return name


def _check_page_citations(
    slug: str, page: WikiPage, extracted_dir: Path
) -> list[dict]:
    """Return list of {slug, citation, reason} for each invalid citation in page body.

    Three failure reasons:
    - malformed: ^[...] marker missing L-L range, or line_start > line_end, or line_start < 1
    - broken_ref: filename not listed in page.sources[]
    - out_of_range: line_end exceeds actual line count of the extracted .txt file
    """
    source_basenames: set[str] = set()
    for s in (page.sources or []):
        source_basenames.update(_citation_source_names(s.file))
    issues: list[dict] = []
    seen_citations: set[str] = set()

    for m in _CITATION_BODY_RE.finditer(page.content or ""):
        filename, raw_start, raw_end = m.group(1), m.group(2), m.group(3)
        line_start, line_end = int(raw_start), int(raw_end)
        citation = m.group(0)
        seen_citations.add(citation)

        if line_start > line_end or line_start < 1:
            issues.append({"slug": slug, "citation": citation, "reason": "malformed"})
            continue

        if filename not in source_basenames:
            issue = {"slug": slug, "citation": citation, "reason": "broken_ref"}
            for s in (page.sources or []):
                saved = _saved_name_for(filename, s.file, Path(extracted_dir))
                if saved:
                    issue["suggested_citation"] = f"^[{saved}:{line_start}-{line_end}]"
                    break
            issues.append(issue)
            continue

        # Check line range against extracted .txt. Sidecars are always written as
        # <stem>.txt (ingest strips the original extension and appends .txt), so
        # try the citation filename directly first, then fall back to stem + ".txt".
        txt_path = Path(extracted_dir) / filename
        if not txt_path.exists():
            txt_path = Path(extracted_dir) / (Path(filename).stem + ".txt")
        if txt_path.exists():
            try:
                line_count = txt_path.read_text(encoding="utf-8").count("\n") + 1
                if line_end > line_count:
                    issues.append({"slug": slug, "citation": citation, "reason": "out_of_range"})
            except OSError:
                pass

    # Catch malformed ^[...] without a valid L-L pattern (not matched by _CITATION_BODY_RE)
    for m in _MALFORMED_CITE_RE.finditer(page.content or ""):
        citation = m.group(0)
        if citation not in seen_citations:
            issues.append({"slug": slug, "citation": citation, "reason": "malformed"})

    return issues


def _has_citations(page: "WikiPage") -> bool:
    """Return True if the page body contains at least one ^[filename:L-L] marker."""
    return bool(_CITATION_BODY_RE.search(page.content or ""))


def _fix_dangling_wikilinks(content: str, existing_slugs: set[str]) -> str:
    """Remove or unlink [[slug]] references whose target page no longer exists.

    List items whose entire content is a dangling link are dropped.
    Inline dangling links are replaced with just their display text.
    """
    lines = content.splitlines(keepends=True)
    result: list[str] = []
    for line in lines:
        stripped = line.rstrip("\n\r")
        m = _LIST_LINK_RE.match(stripped)
        if m:
            slug_part = m.group(1).strip().lower().replace(" ", "-")
            if slug_part not in existing_slugs:
                continue  # drop the whole list-item line

        def _unlink(match: re.Match) -> str:
            inner = match.group(1)
            parts = inner.split("|", 1)
            slug_key = parts[0].strip().lower().replace(" ", "-")
            display = parts[1].strip() if len(parts) > 1 else parts[0].strip()
            if slug_key in existing_slugs:
                return match.group(0)
            if len(parts) == 1:
                # A bare slug reads badly in prose; keep the hyphen in a range such as 2007-09.
                display = re.sub(r"(?<!\d)-|-(?!\d)", " ", display)
            return display

        line = _WIKILINK_RE.sub(_unlink, line)
        result.append(line)
    return "".join(result)


async def cascade_archive(
    archived_slug: str,
    store: "WikiStorage",
    audit_db: Optional["AuditDB"] = None,
    trigger_source: str = TriggerSource.USER,
) -> list[str]:
    """Remove [[archived_slug]] wikilinks from all other active pages immediately.

    Called after any archive transition so dead links don't accumulate between
    lint runs.  Writes a lifecycle_events audit record for each rewritten page.
    Returns list of slugs whose content changed.
    """
    slugs = store.all_slugs()
    # Exclude the just-archived slug so _fix_dangling_wikilinks treats it as gone
    active_slugs: set[str] = set(slugs) - {archived_slug}
    affected: list[str] = []
    for slug in slugs:
        if slug == archived_slug or slug in LINT_SKIP_SLUGS:
            continue
        page = store.read_page(slug)
        if not page or page.status == LifecycleState.ARCHIVED:
            continue
        new_content = _fix_dangling_wikilinks(page.content, active_slugs)
        if new_content != page.content:
            page.content = new_content
            with store.page_lock(slug):
                store.write_page(slug, page)
            affected.append(slug)
            if audit_db:
                await audit_db.record_lifecycle_event(
                    slug, page.status, page.status,
                    f"cascade: [[{archived_slug}]] link removed",
                    trigger_source,
                )
    # Prune the knowledge graph immediately so GET /graph is consistent.
    # The /graph endpoint reads audit.db directly on every request (no in-memory cache),
    # so this takes effect on the next request without any additional invalidation.
    if audit_db:
        await audit_db.delete_graph_node(archived_slug)

    if affected:
        _log.info(
            "cascade_archive: [[%s]] removed from %d page(s): %s",
            archived_slug, len(affected), affected,
        )
    return affected


def suggested_reingest_cmd(file: str, wiki_name: str, size: int) -> str:
    """Return the CLI command a user should run to re-ingest a truncated source.

    ``size`` is the actual source character count stored at the last ingest —
    the exact minimum needed to ingest the full document as it was then.
    Using size directly (not a multiplier) gives the user the most accurate
    value.  If the source has grown since last ingest the re-ingest may still
    truncate, in which case the caller's hint text should say so.
    """
    return f'synthadoc ingest "{file}" -w {wiki_name} --max-source-chars {size} --force'


def find_orphan_slugs(
    page_texts: dict[str, str],
    skip: frozenset[str] = LINT_SKIP_SLUGS,
    skip_source: frozenset[str] = LINT_SKIP_SOURCE_SLUGS,
    *,
    link_texts: dict[str, str] | None = None,
) -> list[str]:
    """Return slugs with no inbound [[wikilinks]] from other content pages.

    page_texts   — orphan candidates (active pages only).  Slugs in this dict
                   that have no inbound links from ``link_texts`` are returned.
    link_texts   — link-graph sources.  When supplied, outgoing links are
                   extracted from this dict instead of ``page_texts``, so that
                   contradicted pages' outgoing links still rescue pages from
                   orphan status without those contradicted pages themselves
                   appearing as orphan candidates.  Defaults to ``page_texts``.
    skip         — slugs never reported as orphans (purpose, index, …).
    skip_source  — slugs whose outgoing links are not counted (index, overview, …).

    Links from skip_source pages and self-links are never counted as inbound
    references — only connections between content pages rescue from orphan.
    """
    source = link_texts if link_texts is not None else page_texts
    referenced: set[str] = set()
    for slug, text in source.items():
        if slug in skip_source:
            continue
        for link in _WIKILINK_RE.findall(text):
            slug_part = link.split("|")[0].split("#")[0].strip()
            target = slug_part.lower().replace(" ", "-")
            if target != slug:  # self-links don't count as inbound references
                referenced.add(target)
    return [s for s in page_texts if s not in referenced and s not in skip]


def find_broken_wikilink_refs(
    page_texts: dict[str, str],
    all_slugs: set[str],
) -> dict[str, list[str]]:
    """Return {slug: [dead_ref, ...]} for each page containing broken [[wikilinks]].

    page_texts maps slug → body text (frontmatter stripped by caller) for the
    pages to *scan* (typically active pages only).
    all_slugs is the complete set of existing page slugs (valid link targets).

    A ref is broken when its normalised form (lower-cased, spaces→hyphens,
    ``|display`` and ``#anchor`` suffixes stripped) is absent from all_slugs.
    Duplicate dead refs within the same page are de-duplicated.

    Returns an empty dict when no broken links are found.
    """
    result: dict[str, list[str]] = {}
    for slug, text in page_texts.items():
        seen: set[str] = set()
        broken: list[str] = []
        for raw in _WIKILINK_SLUG_RE.findall(text):
            norm = raw.strip().lower().replace(" ", "-")
            if norm and norm not in all_slugs and norm not in seen:
                seen.add(norm)
                broken.append(norm)
        if broken:
            result[slug] = broken
    return result


def find_broken_citation_refs(
    store: "WikiStorage",
    extracted_dir: Path,
    *,
    slugs: list[str] | None = None,
    exclude_archived: bool = True,
) -> dict[str, list[dict]]:
    """Return {slug: [{"citation": str, "reason": str}, ...]} for pages
    with broken ^[file:L-L] markers.

    Each dict in the list has:
      "citation" — the raw marker text, e.g. "^[bio.txt:5-12]"
      "reason"   — "broken_ref" | "malformed" | "out_of_range"
      "suggested_citation" — only when the right marker is known for certain

    When *slugs* is omitted, all non-system pages are scanned.  Archived pages
    are excluded by default (*exclude_archived=True*) because the broken-citation
    resolver skips them — reporting unfixable issues produces noise.  Pass
    ``exclude_archived=False`` only when scanning for archival/audit purposes.
    """
    candidates = slugs if slugs is not None else store.list_pages()
    result: dict[str, list[dict]] = {}
    for slug in candidates:
        page = store.read_page(slug)
        if page is None:
            continue
        if exclude_archived and page.status == LifecycleState.ARCHIVED:
            continue
        issues = _check_page_citations(slug, page, extracted_dir)
        if issues:
            # Strip the "slug" key — callers get it from the dict key
            result[slug] = [{k: v for k, v in i.items() if k != "slug"} for i in issues]
    return result


_NO_ISSUE_RE = re.compile(
    r"^\s*(no\s+issue|no\s+real\s+issue|none|n/?a|not\s+applicable|"
    r"defensible|nuanced|acceptable|ok|okay|accurate|correct|fine)\b",
    re.IGNORECASE,
)


def _is_substantive_warning(item: dict) -> bool:
    """Return True only when the concern describes a real problem.

    The adversarial LLM sometimes returns items whose concern field says
    "No issue", "Defensible", "N/A", etc. — i.e. the model followed the
    instruction to list claims but then concluded there was no problem.
    Counting those as warnings inflates lint_warnings and causes the gate
    to block pages that are actually clean.
    """
    concern = (item.get("concern") or "").strip()
    if not concern:
        return False
    return not _NO_ISSUE_RE.match(concern)


def _parse_adversarial_response(text: str) -> list[dict]:
    """Parse LLM adversarial response into list of {claim, concern} dicts.

    Robust to common LLM formatting quirks: markdown fences, preamble text
    before the JSON array, and trailing commentary after it.
    Returns an empty list (not None) on complete parse failure — callers must
    log a warning when the response was non-empty but yielded no items.

    Advisory "no issue" entries (concern starts with "No issue", "N/A",
    "Defensible", etc.) are filtered out — the model should return [] for
    clean content, but sometimes annotates each claim before deciding it's
    fine.  Counting those non-findings as warnings would inflate the gate
    threshold and block pages that are substantively correct.
    """
    raw = text.strip()
    # Fast path: strip markdown fences and try direct parse.
    raw_stripped = re.sub(r"^```(?:json)?\s*\n?", "", raw)
    raw_stripped = re.sub(r"\n?```\s*$", "", raw_stripped).strip()
    # Fast path 2: response is an empty array (possibly with trailing commentary).
    # Some providers (notably opencode) append explanatory prose after the JSON
    # array, e.g. "[]\n\nThe page is a structural index…".  The json.loads call
    # below rejects that because of the trailing text, so we intercept it here
    # before the fallback regex loop.  This also handles ```json\n[]\n``` blocks
    # after fence-stripping above.
    if re.match(r"^\[\s*\]", raw_stripped):
        return []
    for candidate in (raw_stripped, raw):
        try:
            parsed = _json.loads(candidate)
            if isinstance(parsed, list):
                return [
                    {"claim": item.get("claim"), "concern": item.get("concern")}
                    for item in parsed
                    if isinstance(item, dict) and _is_substantive_warning(item)
                ]
        except Exception:
            pass
    # Fallback: extract the first [...] block from within preamble/postamble text.
    # Handles responses like "Based on my review:\n[{...}]" that json.loads rejects.
    m = re.search(r"\[.*?\]", raw, re.DOTALL)
    if m:
        try:
            parsed = _json.loads(m.group(0))
            if isinstance(parsed, list):
                return [
                    {"claim": item.get("claim"), "concern": item.get("concern")}
                    for item in parsed
                    if isinstance(item, dict) and _is_substantive_warning(item)
                ]
        except Exception:
            pass
    return []


class LintFocus:
    """Named constants for lint report focus categories."""
    CONTRADICTED = "contradicted"
    ORPHANS      = "orphans"
    ADVERSARIAL  = "adversarial"
    TRUNCATED    = "truncated"
    STALE        = "stale"
    ALL: frozenset[str] = frozenset({"contradicted", "orphans", "adversarial", "truncated"})


@dataclass
class LintStateSummary:
    contradicted: list[str]
    orphans: list[str]
    adv_pages: list[dict]                                   # [{slug, warnings: list[dict]}]
    truncated_pages: list[dict] = field(default_factory=list)  # [{slug, file, size}]
    # Pages the adversarial gate holds in 'contradicted' (no source conflict).
    # Listed apart from `contradicted` so a held page is not counted as one.
    held: list[str] = field(default_factory=list)


def read_current_lint_state(store: WikiStorage) -> LintStateSummary:
    """Scan wiki pages and return contradictions, orphans, adversarial warnings, and truncated sources.

    Reads from WikiStorage directly — no LLM, no server required.
    """
    slugs = store.list_pages()
    contradicted: list[str] = []
    held: list[str] = []
    page_bodies: dict[str, str] = {}      # active only — orphan candidates
    all_page_bodies: dict[str, str] = {}  # active + contradicted — link-graph sources
    adv_pages: list[dict] = []
    truncated_pages: list[dict] = []

    for slug in slugs:
        page = store.read_page(slug)
        if page is None:
            continue
        # Only active pages are orphan candidates.  Archived, draft, and stale
        # pages with no inbound links are intentionally out of circulation and
        # should not appear as orphan findings.  Pages with no explicit status
        # (e.g. manually-written or test fixtures) are treated the same as
        # active — they are real content pages.
        #
        # Contradicted pages are excluded from the orphan-candidate set but
        # their outgoing [[wikilinks]] still count in the link graph.  Without
        # this, a contradicted page's links disappear from the graph, causing
        # pages it referenced to falsely re-appear as orphans.
        if page.status in {LifecycleState.ACTIVE, ""}:
            page_bodies[slug] = page.content or ""
            all_page_bodies[slug] = page.content or ""
        elif page.status == LifecycleState.CONTRADICTED:
            all_page_bodies[slug] = page.content or ""
        if slug in LINT_SKIP_SLUGS:
            continue
        if page.status == LifecycleState.CONTRADICTED:
            if is_adversarial_hold(page.status, page.contradiction_note,
                                   bool(page.lint_warnings)):
                held.append(slug)
            else:
                contradicted.append(slug)
        if page.lint_warnings:
            adv_pages.append({"slug": slug, "warnings": list(page.lint_warnings)})
        for src in (page.sources or []):
            if getattr(src, "truncated", False):
                truncated_pages.append({"slug": slug, "file": src.file, "size": src.size})

    orphans = find_orphan_slugs(page_bodies, link_texts=all_page_bodies)
    return LintStateSummary(
        contradicted=contradicted,
        orphans=orphans,
        adv_pages=adv_pages,
        truncated_pages=truncated_pages,
        held=held,
    )


# ── Adversarial content-hash cache ────────────────────────────────────────────
# Persists between lint runs so the adversarial LLM is NOT re-called for pages
# whose content is unchanged.  Without this, LLM non-determinism causes
# borderline pages to cross the gate threshold on repeated lint runs, growing
# the contradicted count even when nothing in the wiki has changed.
#
# Format: {slug: sha256_hex_of_page_content}
# Stored at: <wiki_root>/.synthadoc/adv_hashes.json

_ADV_HASHES_REL = Path(".synthadoc") / "adv_hashes.json"


def _content_hash(content: str) -> str:
    """Return a short SHA-256 hex digest of the page content."""
    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()


def _load_adv_hash_cache(wiki_root: Path) -> dict[str, str]:
    """Load the adversarial content-hash cache from disk; return empty dict on any error."""
    path = wiki_root / _ADV_HASHES_REL
    if not path.exists():
        return {}
    try:
        data = _json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
    except Exception:  # noqa: BLE001
        return {}


def _save_adv_hash_cache(wiki_root: Path, cache: dict[str, str]) -> None:
    """Persist the adversarial content-hash cache to disk, ignoring write errors."""
    path = wiki_root / _ADV_HASHES_REL
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


# ──────────────────────────────────────────────────────────────────────────────


class LintAgent(BaseAgent):
    def __init__(self, provider: LLMProvider, store: WikiStorage,
                 log_writer: "LogWriter | None" = None, confidence_threshold: float = 0.85,
                 audit_db: AuditDB | None = None,
                 adversarial_provider: LLMProvider | None = None,
                 adversarial_max_per_page: int = 2,
                 adversarial_concurrency: int = 8,
                 wiki_root: "Path | str | None" = None,
                 cfg: "Config | None" = None,
                 progress_cb: "Optional[object]" = None,
                 search: "Optional[object]" = None) -> None:
        super().__init__(provider, cfg)
        self._store = store
        self._log = log_writer
        self._threshold = confidence_threshold
        self._audit = audit_db
        self._adversarial_provider = adversarial_provider or provider
        self._adversarial_max_per_page = adversarial_max_per_page
        self._adversarial_concurrency = adversarial_concurrency
        self._wiki_root = Path(wiki_root) if wiki_root else self._store._root.parent
        self._progress_cb = progress_cb
        self._search = search

    async def _emit_progress(self, data: dict) -> None:
        if self._progress_cb is not None:
            try:
                await self._progress_cb(data) # type: ignore
            except Exception:
                pass

    def _find_orphans(self, slugs: list[str]) -> list[str]:
        # Only active pages (and pages with no explicit status) participate in the
        # orphan graph — archived, draft, and stale pages are intentionally out of
        # circulation and must not be flagged as orphans.
        page_texts = {}
        for slug in slugs:
            page = self._store.read_page(slug)
            if page and page.status in {LifecycleState.ACTIVE, ""}:
                page_texts[slug] = page.content or ""
        return find_orphan_slugs(page_texts)

    def _clean_dangling_links(self, slugs: list[str]) -> int:
        slug_set = set(slugs)
        fixed = 0
        for slug in slugs:
            page = self._store.read_page(slug)
            if not page:
                continue
            new_content = _fix_dangling_wikilinks(page.content, slug_set)
            if new_content != page.content:
                page.content = new_content
                self._store.write_page(slug, page)
                fixed += 1
        return fixed

    def _check_truncated_sources(self, slug: str, page) -> list[str]:
        """Return warning strings for any sources flagged as truncated."""
        warnings = []
        for src in (page.sources or []):
            if getattr(src, "truncated", False):
                max_chars = getattr(
                    getattr(self._cfg, "ingest", None), "max_source_chars", 32000
                )
                warnings.append(
                    f"[WARN] {slug}.md: source '{src.file}' was truncated at ingest "
                    f"(source exceeded max_source_chars={max_chars}).\n"
                    f"       Source has {src.size:,} chars at last ingest — need --max-source-chars >= {src.size:,}.\n"
                    f"       To re-ingest the full document (this source only):\n"
                    f"         synthadoc ingest {src.file} --max-source-chars {src.size} --force\n"
                    f"       To raise the limit for all future ingests:\n"
                    f"         set [ingest] max_source_chars = {src.size} in your config\n"
                    f"       Note: if still truncated after re-ingest, the source has grown since last ingest — increase the limit further."
                )
        return warnings

    def _build_graph(self) -> tuple[list[dict], list[dict]]:
        """Extract weighted graph from all pages and run Louvain clustering.

        Returns (nodes, edges) where each node has {slug, cluster_id} and each
        edge has {from_slug, to_slug, weight, edge_type}.  Self-links are
        ignored.  Edge weight combines wikilink occurrences (+1 each) and
        co-source connections (+2 per shared source hash).  edge_type is one
        of 'wikilink', 'co_source', or 'mixed'.
        """
        # Only include pages with a validated lifecycle state (active, stale, contradicted).
        # Draft pages are unreviewed content; archived pages are retired.  Neither should
        # appear in the knowledge graph, which represents the validated knowledge network.
        _GRAPH_STATES = frozenset({
            LifecycleState.ACTIVE,
            LifecycleState.STALE,
            LifecycleState.CONTRADICTED,
        })
        _page_cache: dict[str, WikiPage] = {}
        for _s in self._store.list_pages():
            if _s in SYSTEM_PAGE_SLUGS:
                continue
            _p = self._store.read_page(_s)
            if _p is not None and _p.status in _GRAPH_STATES:
                _page_cache[_s] = _p
        slugs = list(_page_cache)
        if not slugs:
            return [], []

        all_slugs = set(slugs)
        edge_counts: dict[tuple[str, str], int] = defaultdict(int)
        wikilink_pairs: set[tuple[str, str]] = set()
        source_map: dict[str, set[str]] = {}

        # Pass 1: wikilink edges + source hash extraction in one read per page
        for slug in slugs:
            page = _page_cache[slug]
            for match in _WIKILINK_RE.finditer(page.content or ""):
                target = match.group(1).split("|")[0].strip()
                if target and target != slug and target in all_slugs:
                    edge_counts[(slug, target)] += 1
                    wikilink_pairs.add((slug, target))
            if page.sources:
                hashes = {s.hash for s in page.sources if s.hash}
                if hashes:
                    source_map[slug] = hashes

        # Pass 2: co-source edges — pages sharing a source hash get +2 per shared source.
        # Pairs come from an index of pages per source, so the cost follows the
        # pages each source produced rather than every pair of pages in the wiki.
        # Only store in canonical (min, max) direction to avoid spurious reverse edges.
        pages_by_source: dict[str, list[str]] = defaultdict(list)
        for slug, hashes in source_map.items():
            for source_hash in hashes:
                pages_by_source[source_hash].append(slug)
        shared_sources: dict[tuple[str, str], int] = defaultdict(int)
        for pages in pages_by_source.values():
            for i, s1 in enumerate(pages):
                for s2 in pages[i + 1:]:
                    shared_sources[(s1, s2) if s1 < s2 else (s2, s1)] += 1
        for pair, shared in shared_sources.items():
            edge_counts[pair] += shared * 2
        cosource_slugs = set(shared_sources)

        # Undirected graph: each page pair appears as one canonical edge (min slug → max slug)
        # for co-source; wikilinks are directed and already stored as (src, dst) in pass 1.
        G = nx.Graph()
        G.add_nodes_from(slugs)
        for (src, dst), weight in edge_counts.items():
            if G.has_edge(src, dst):
                G[src][dst]["weight"] += weight
            else:
                G.add_edge(src, dst, weight=weight)

        # Louvain requires undirected graph
        if _LOUVAIN_AVAILABLE and G.number_of_nodes() > 0:
            # Fixed seed: the same wiki keeps the same cluster ids (and colours) between runs.
            partition = community_louvain.best_partition(G, random_state=0)
        else:
            partition = {slug: 0 for slug in slugs}

        nodes = [
            {"slug": slug, "cluster_id": int(partition.get(slug, 0))}
            for slug in slugs
        ]
        edges = []
        for src, dst, data in G.edges(data=True):
            canonical = (min(src, dst), max(src, dst))
            has_wikilink = (src, dst) in wikilink_pairs or (dst, src) in wikilink_pairs
            has_cosource = canonical in cosource_slugs
            if has_wikilink and has_cosource:
                edge_type = "mixed"
            elif has_cosource:
                edge_type = "co_source"
            else:
                edge_type = "wikilink"
            edges.append({"from_slug": src, "to_slug": dst, "weight": data["weight"], "edge_type": edge_type})
        return nodes, edges

    async def _adversarial_single(self, slug: str, content: str) -> tuple[list[dict], int]:
        """Adversarially review one page. Always returns; never raises (rate-limits are caught)."""
        n = self._adversarial_max_per_page
        prompt = (
            "You are a skeptical editor reviewing a wiki page compiled from source documents.\n\n"
            f"List up to {n} claim{'s' if n != 1 else ''} in this page that are clearly overstated or directly\n"
            "contradict well-established facts. Only flag issues you are highly confident\n"
            "about — if a claim is defensible or nuanced, DO NOT include it.\n\n"
            "IMPORTANT: Only include an entry when the concern describes a real problem.\n"
            "Do NOT include entries where the concern would say 'No issue', 'Defensible',\n"
            "'N/A', 'Accurate', 'Acceptable', or any equivalent. Those are not warnings.\n"
            "If the page is clean, return an empty array — do not annotate claims you decided to skip.\n\n"
            "For each genuine concern:\n"
            "1. Quote the exact claim (one sentence or phrase)\n"
            "2. Explain the specific concern concisely\n\n"
            "If you find no issues, return ONLY: []\n\n"
            "Return ONLY a JSON array, no markdown fences, no reasoning, no explanation:\n"
            '[{"claim": "...", "concern": "..."}, ...]\n\n'
            "Do NOT write any reasoning, thinking, or explanation before or after the array. "
            "Your entire response must be the JSON array and nothing else.\n\n"
            f"--- PAGE CONTENT ---\n{content[:3000]}"
        )
        _agents_cfg = getattr(self._cfg, "agents", None) if self._cfg else None
        _adv_max_tokens = int(getattr(_agents_cfg, "query_max_tokens", 8192) or 8192)
        try:
            resp = await self._adversarial_provider.complete(
                messages=[Message(role="user", content=prompt)],
                temperature=0.0,
                max_tokens=_adv_max_tokens,
            )
            warnings = _parse_adversarial_response(resp.text)
            # Truncate: the LLM may return more items than asked (ignoring "up to N").
            # Storing extras inflates lint_warnings and skews _skip_resolve_for_gate.
            warnings = warnings[:n]
            # Warn only when the response is non-empty AND does not start with []
            # (possibly followed by explanatory prose).  A response like
            # "[]\n\nThe page is a structural index…" is a valid "no warnings"
            # answer — the provider returned the correct JSON and then explained
            # why; _parse_adversarial_response already handled it.  Checking the
            # raw text with re.match avoids false-positive warnings for this case.
            if not warnings and resp.text.strip() and not re.match(r"^\s*\[\s*\]", resp.text):
                # Non-empty response that yielded no warnings — likely unparseable JSON.
                _log.warning(
                    "[adversarial] unparseable response for slug=%s — "
                    "treating as no warnings. raw=%r",
                    slug, resp.text[:300],
                )
            else:
                _log.debug("[adversarial] slug=%s → %d warning(s)", slug, len(warnings))
            return warnings, resp.total_tokens
        except Exception as exc:
            err = str(exc).lower()
            if "429" in str(exc) or "rate limit" in err or "rate_limit" in err or "too many" in err:
                _log.warning(
                    "[adversarial] rate-limited for slug=%s — adversarial pass skipped. "
                    "Lower adversarial_concurrency (currently %d) or use a higher rate-limit tier.",
                    slug, self._adversarial_concurrency,
                )
                return [{"claim": None,
                         "concern": "adversarial-pass-skipped: rate limit — consider a paid model or a higher rate-limit tier"}], 0
            _log.warning("[adversarial] unexpected error for slug=%s: %s", slug, exc)
            return [], 0

    def _run_content_health_scan(self, slugs: list[str]) -> None:
        """Refresh content_health_issues for all active pages."""
        from synthadoc.agents.content_health_scanner import refresh_wiki_health_issues
        thin_min: int = 50
        if self._cfg is not None:
            thin_min = int(getattr(getattr(self._cfg, "content_health", None), "thin_section_min_words", 50))
        refresh_wiki_health_issues(self._store, slugs=slugs, thin_section_min_words=thin_min, skip_slugs=LINT_SKIP_SLUGS)

    def _clear_warnings(self, slugs: list[str]) -> None:
        """Remove every page's adversarial warnings, and forget that those pages were
        reviewed. Without the second step an unchanged page is never looked at again,
        so its warnings, and any hold that rests on them, could not come back or lift."""
        adv_cache = _load_adv_hash_cache(self._wiki_root)
        forgotten = False
        for slug in slugs:
            if slug in LINT_SKIP_SLUGS:
                continue
            page = self._store.read_page(slug)
            if page and page.lint_warnings:
                page.lint_warnings = []
                self._store.write_page(slug, page)
                forgotten = adv_cache.pop(slug, None) is not None or forgotten
        if forgotten:
            _save_adv_hash_cache(self._wiki_root, adv_cache)

    async def _run_adversarial_pass(self, slugs: list[str]) -> tuple[list[dict], int, int]:
        """Concurrent adversarial review of all non-skip pages.

        Returns (adversarial_warnings_list, total_tokens, adversarial_demotions).
        adversarial_warnings_list: [{slug, warnings}] for pages with at least one warning.
        adversarial_demotions: count of pages auto-transitioned to contradicted this pass.

        Pages whose content is unchanged since the last scan are skipped (LLM not
        called, existing lint_warnings kept) so LLM non-determinism cannot fire the
        adversarial gate on repeated lint runs when nothing in the wiki has changed.
        """
        scan = [
            (s, self._store.read_page(s))
            for s in slugs
            if s not in LINT_SKIP_SLUGS
        ]
        scan = [(s, p) for s, p in scan if p is not None]
        if not scan:
            return [], 0, 0

        # Load persistent content-hash cache to detect unchanged pages.
        adv_cache = _load_adv_hash_cache(self._wiki_root)
        cache_dirty = False

        # Partition: pages with matching hash skip the LLM; others get a fresh call.
        cached_pairs: list[tuple[str, "WikiPage"]] = []  # type: ignore[name-defined]
        fresh_pairs:  list[tuple[str, "WikiPage"]] = []  # type: ignore[name-defined]
        for slug, page in scan:
            if adv_cache.get(slug) == _content_hash(page.content or ""):
                cached_pairs.append((slug, page))
            else:
                fresh_pairs.append((slug, page))

        sem = asyncio.Semaphore(self._adversarial_concurrency)
        _adv_done = 0
        _adv_total = len(fresh_pairs)   # only fresh pages go through the LLM
        _cached_count = len(cached_pairs)

        async def _bounded(slug: str, content: str) -> tuple[list[dict], int]:
            nonlocal _adv_done
            async with sem:
                result = await self._adversarial_single(slug, content)
            _adv_done += 1
            cached_note = f", {_cached_count} cached" if _cached_count else ""
            await self._emit_progress({
                "phase": "adversarial",
                "done": _adv_done,
                "total": _adv_total,
                "message": f"Adversarial review: {_adv_done}/{_adv_total} pages{cached_note}",
            })
            return result

        # Run LLM only for fresh pages.
        fresh_results: list[tuple[list[dict], int]] = (
            list(await asyncio.gather(*(_bounded(s, p.content) for s, p in fresh_pairs)))
            if fresh_pairs else []
        )

        all_warnings: list[dict] = []
        total_tokens = 0
        adv_demotions = 0

        # Fresh pages: update warnings, write, run gate, update cache.
        for (slug, page), (warnings, tokens) in zip(fresh_pairs, fresh_results):
            total_tokens += tokens
            # Rate-limit sentinel: a single entry with claim=None and "rate limit"
            # in the concern.  Writing it would pollute page.lint_warnings with a
            # transient infrastructure error and cause downstream lint checks (e.g.
            # the contradiction resolver's stale-metadata check) to fail
            # unnecessarily.  Skip the write so the page keeps its existing warnings;
            # leave the cache entry absent so the page gets a fresh adversarial pass
            # on the next lint run once rate limits recover.
            if (len(warnings) == 1
                    and warnings[0].get("claim") is None
                    and "rate limit" in (warnings[0].get("concern") or "").lower()):
                _log.warning(
                    "[adversarial] rate-limited for slug=%s — skipping page update; "
                    "will retry on next lint run", slug,
                )
                continue
            # Evidence the gate holds this page, taken before the fresh warnings
            # replace the old ones: a page demoted before the marker note existed
            # is recognised by its old warnings.
            was_hold = is_adversarial_hold(page.status, page.contradiction_note,
                                           bool(page.lint_warnings))
            page.lint_warnings = warnings
            self._store.write_page(slug, page)
            if await self._apply_adversarial_gate(slug, page, warnings, was_hold=was_hold):
                adv_demotions += 1
            if warnings:
                all_warnings.append({"slug": slug, "warnings": warnings})
            adv_cache[slug] = _content_hash(page.content or "")
            cache_dirty = True

        # Cached pages: content unchanged — report existing warnings, skip gate
        # (it already fired when the page was first scanned, and the page status
        # already reflects that decision).
        for slug, page in cached_pairs:
            if page.lint_warnings:
                all_warnings.append({"slug": slug, "warnings": page.lint_warnings})

        if cache_dirty:
            _save_adv_hash_cache(self._wiki_root, adv_cache)

        return all_warnings, total_tokens, adv_demotions

    async def _apply_adversarial_gate(
        self, slug: str, page: "WikiPage", warnings: list[dict],
        was_hold: Optional[bool] = None,
    ) -> bool:
        """Demote *page* to contradicted if its warning count meets the gate threshold.

        Returns True if the page was demoted, False otherwise (gate disabled,
        threshold not met, or page already in a non-gateable state).
        """
        if self._cfg is None:
            return False
        threshold = self._cfg.lint.adversarial_gate_threshold
        if threshold is None or threshold <= 0:
            return False
        if len(warnings) < threshold:
            if was_hold is None:
                was_hold = is_adversarial_hold(page.status, page.contradiction_note,
                                               bool(page.lint_warnings))
            if was_hold:
                await self._release_adversarial_hold(slug, page, len(warnings), threshold)
            return False
        if page.status not in (LifecycleState.ACTIVE, LifecycleState.STALE):
            return False
        if not page.contradiction_note:
            page.contradiction_note = (
                f"{ADVERSARIAL_HOLD_NOTE_PREFIX} {len(warnings)} warning(s) >= "
                f"threshold {threshold}; edit the flagged claims to release it"
            )
        await self._transition(
            slug, page, page.status, LifecycleState.CONTRADICTED,
            f"auto-demoted: adversarial gate — "
            f"{len(warnings)} warning(s) ≥ threshold {threshold}",
        )
        return True

    async def _release_adversarial_hold(
        self, slug: str, page: "WikiPage", warning_count: int, threshold: int
    ) -> None:
        """Release a page the gate holds once a fresh pass is below the threshold.

        The caller has already established that the gate held the page (the marker
        note, or old warnings on a page demoted before the marker existed). A page
        with its own contradiction note is a real conflict and is never released.
        """
        if page.status != LifecycleState.CONTRADICTED:
            return
        note = (page.contradiction_note or "").strip()
        if note and not note.startswith(ADVERSARIAL_HOLD_NOTE_PREFIX):
            return
        page.contradiction_note = None
        await self._transition(
            slug, page, LifecycleState.CONTRADICTED, LifecycleState.ACTIVE,
            f"adversarial hold released — {warning_count} warning(s) < threshold {threshold}",
        )

    async def _skip_resolve_for_gate(
        self, slug: str, page: "WikiPage", report: LintReport
    ) -> bool:
        """Block auto-resolve when the page still exceeds the adversarial gate threshold.

        Promoting a page that still has ≥ threshold warnings would be immediately
        undone by the next lint run, creating an active↔contradicted cycle.

        Returns True (caller must skip resolve) if the gate blocks promotion,
        False if auto-resolve may proceed normally.
        """
        if self._cfg is None:
            return False
        threshold = self._cfg.lint.adversarial_gate_threshold
        if threshold is None or threshold <= 0:
            return False
        warning_count = len(page.lint_warnings or [])
        if warning_count < threshold:
            return False
        reason = (
            f"Auto-resolve skipped: the adversarial check flagged {warning_count} "
            f"claim(s) on this page (threshold {threshold}). Fix them, then run lint again."
        )
        _log.warning(
            "[lint] auto-resolve skipped: %s — adversarial gate: "
            "%d warning(s) ≥ threshold %d. Edit page content to "
            "address flagged claims first.",
            slug, warning_count, threshold,
        )
        report.adversarial_gate_skipped_resolve.append(slug)
        page.unresolved_note = reason
        self._store.write_page(slug, page)
        if self._audit:
            await self._audit.record_lifecycle_event(
                slug,
                LifecycleState.CONTRADICTED,
                LifecycleState.CONTRADICTED,
                f"auto-resolve skipped: adversarial gate — "
                f"{warning_count} warning(s) ≥ threshold {threshold}",
                TriggerSource.LINT,
            )
        return True

    async def _transition(self, slug: str, page: "WikiPage", from_state: str,
                          to_state: str, reason: str) -> None:
        if self._audit:
            await self._audit.set_page_state(slug, to_state, TriggerSource.LINT)
            await self._audit.record_lifecycle_event(
                slug, from_state, to_state, reason, TriggerSource.LINT,
                content_snapshot=page.content or None,
            )
        clear_stale_fix_record_on_fresh_contradiction(page, from_state, to_state)
        page.status = to_state
        self._store.write_page(slug, page)
        if self._search is not None:
            self._search.invalidate_index() # type: ignore

    async def _is_url_unavailable(self, url: str) -> bool:
        """Return True only if URL is definitively gone (404/410 or YouTube VideoUnavailable).
        Returns False on timeout, connection error, or any ambiguous failure — avoid false positives.
        """
        import re as _re
        _YT = _re.compile(
            r'(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})'
        )
        m = _YT.search(url)
        if m:
            _log.debug("lifecycle url-check [youtube] id=%s url=%s", m.group(1), url)
            try:
                from youtube_transcript_api import YouTubeTranscriptApi
                from youtube_transcript_api._errors import VideoUnavailable
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(
                    None,
                    lambda: YouTubeTranscriptApi.get_transcript(m.group(1))  # type: ignore[attr-defined]
                )
                _log.debug("lifecycle url-check [youtube] unavailable=%s url=%s", False, url)
                return False
            except Exception as exc:
                # Only VideoUnavailable is a definitive signal
                try:
                    result = isinstance(exc, VideoUnavailable)
                except NameError:
                    result = False
                _log.debug("lifecycle url-check [youtube] unavailable=%s url=%s", result, url)
                return result

        # Generic URL: HTTP HEAD
        _log.debug("lifecycle url-check [http-head] url=%s", url)
        try:
            import dataclasses
            from synthadoc.core.url_policy import url_policy_from_config
            from synthadoc.security.ssrf import guarded_client
            if getattr(self, "_url_check_policy", None) is None:
                # May resolve registry host names (blocking), so keep it off the event loop.
                policy = await asyncio.to_thread(url_policy_from_config, self._cfg)
                self._url_check_policy = dataclasses.replace(
                    policy, total_timeout=5.0, connect_timeout=5.0)
            async with guarded_client(self._url_check_policy) as client:
                resp = await client.head(url)
                _log.debug("lifecycle url-check [http-head] status=%d url=%s", resp.status_code, url)
                return resp.status_code in (404, 410)
        except Exception as exc:
            _log.debug("lifecycle url-check [http-head] error=%s url=%s", type(exc).__name__, url)
            return False  # timeout / connection error = assume available

    async def _run_lifecycle_checks(self, slugs: list[str], report: LintReport,
                                     check_url_availability: bool = False,
                                     url_staleness_days: int = 0,
                                     promote_drafts: bool = True) -> None:
        raw_sources_dir = self._wiki_root / "raw_sources"
        _auto_archived_slugs: list[str] = []
        for slug in slugs:
            if slug in LINT_SKIP_SLUGS:
                continue
            try:
                page = self._store.read_page(slug)
                if not page:
                    continue
                current = page.status

                # Check 1: archived detection -- source file no longer on disk / URL unavailable
                if current in (LifecycleState.ACTIVE, LifecycleState.STALE, LifecycleState.DRAFT):
                    for src_ref in page.sources:
                        if src_ref.file and not is_url(src_ref.file):
                            if raw_sources_dir.exists():
                                src_path = raw_sources_dir / src_ref.file
                                if not src_path.exists():
                                    # fallback: file may already carry the raw_sources/ prefix
                                    src_path = self._wiki_root / src_ref.file
                                if not src_path.exists():
                                    local_sources = [
                                        s for s in page.sources
                                        if s.file and not is_url(s.file)
                                    ]
                                    all_missing = all(
                                        not (
                                            (raw_sources_dir / s.file).exists()
                                            or (self._wiki_root / s.file).exists()
                                        )
                                        for s in local_sources
                                    )
                                    if all_missing:
                                        await self._transition(
                                            slug, page, current,
                                            LifecycleState.ARCHIVED,
                                            "all source files no longer on disk",
                                        )
                                        report.lifecycle_archived += 1
                                        _auto_archived_slugs.append(slug)
                                        current = LifecycleState.ARCHIVED
                                    else:
                                        await self._transition(
                                            slug, page, current,
                                            LifecycleState.STALE,
                                            "source file no longer on disk; other sources remain",
                                        )
                                        report.lifecycle_stale += 1
                                        current = LifecycleState.STALE
                                    break
                        # URL archived: HTTP HEAD or YouTube availability (opt-in)
                        elif src_ref.file and is_url(src_ref.file) and check_url_availability:
                            _log.debug("lifecycle archived-check [url] slug=%s url=%s", slug, src_ref.file)
                            if await self._is_url_unavailable(src_ref.file):
                                _log.debug("lifecycle archived [url] slug=%s url=%s → archived", slug, src_ref.file)
                                await self._transition(slug, page, current,
                                                       LifecycleState.ARCHIVED,
                                                       "URL source no longer available")
                                report.lifecycle_archived += 1
                                _auto_archived_slugs.append(slug)
                                current = LifecycleState.ARCHIVED
                                break

                if current == LifecycleState.ARCHIVED:
                    # Bootstrap DB entry for pages archived via frontmatter that have
                    # never been through the lifecycle system (no page_states row yet).
                    # Pages archived via _transition() already have a row, so this is a no-op for them.
                    if self._audit:
                        db_state = await self._audit.get_page_state(slug)
                        if not db_state:
                            await self._audit.set_page_state(
                                slug, LifecycleState.ARCHIVED, TriggerSource.LINT
                            )
                            await self._audit.record_lifecycle_event(
                                slug,
                                LifecycleState.ARCHIVED,
                                LifecycleState.ARCHIVED,
                                "bootstrapped from frontmatter: page was already archived",
                                TriggerSource.LINT,
                            )
                    continue

                # Check 2: stale detection -- source file hash changed
                # Contradicted pages are checked but NOT demoted: the contradiction
                # flag takes priority and must be resolved before stale state is
                # considered.  Demoting a contradicted page to stale silently loses
                # the flag and prevents lint from reporting the unresolved conflict.
                if current in (LifecycleState.ACTIVE, LifecycleState.CONTRADICTED) and self._audit:
                    for src_ref in page.sources:
                        if src_ref.file and not is_url(src_ref.file):
                            src_path = raw_sources_dir / src_ref.file
                            if not src_path.exists():
                                src_path = self._wiki_root / src_ref.file
                            if src_path.exists():
                                current_hash = hashlib.sha256(src_path.read_bytes()).hexdigest()
                                record = await self._audit.find_by_source_path(str(src_path))
                                if record and record.get("source_hash") is not None and record.get("source_hash") != current_hash:
                                    if current == LifecycleState.CONTRADICTED:
                                        # Source changed, but contradiction must be resolved first.
                                        # Skip stale demotion to preserve the contradiction flag.
                                        break
                                    await self._transition(slug, page, current,
                                                           LifecycleState.STALE,
                                                           "source file modified since last ingest")
                                    report.lifecycle_stale += 1
                                    current = LifecycleState.STALE
                                    break
                        # URL stale: age-based (no network call)
                        elif src_ref.file and is_url(src_ref.file) and url_staleness_days > 0 and self._audit:
                            if current == LifecycleState.CONTRADICTED:
                                break  # contradiction takes priority over URL staleness
                            record = await self._audit.find_by_source_path(src_ref.file)
                            if record and record.get("ingested_at"):
                                try:
                                    ingested_dt = datetime.fromisoformat(record["ingested_at"])
                                    if ingested_dt.tzinfo is None:
                                        ingested_dt = ingested_dt.replace(tzinfo=timezone.utc)
                                    age_days = (datetime.now(timezone.utc) - ingested_dt).days
                                    _log.debug(
                                        "lifecycle stale-check [url] slug=%s url=%s age_days=%d threshold=%d",
                                        slug, src_ref.file, age_days, url_staleness_days,
                                    )
                                    if age_days > url_staleness_days:
                                        _log.debug("lifecycle stale [url] slug=%s url=%s → stale", slug, src_ref.file)
                                        await self._transition(slug, page, LifecycleState.ACTIVE,
                                                               LifecycleState.STALE,
                                                               f"URL source not re-ingested in {age_days} days")
                                        report.lifecycle_stale += 1
                                        current = LifecycleState.STALE
                                        break
                                except (ValueError, TypeError):
                                    pass  # malformed timestamp — skip

                # Check 3: draft promotion (skipped for stale-only runs)
                if promote_drafts and current == LifecycleState.DRAFT:
                    await self._transition(slug, page, LifecycleState.DRAFT,
                                           LifecycleState.ACTIVE, "lint passed")
                    report.lifecycle_promoted += 1
                    current = LifecycleState.ACTIVE

                # Check 4: manual-edit sync -- frontmatter state differs from DB
                if self._audit:
                    db_state = await self._audit.get_page_state(slug)
                    if current in LifecycleState.ALL:
                        if db_state and db_state["state"] != current:
                            await self._audit.set_page_state(slug, current, TriggerSource.MANUAL_EDIT)
                            await self._audit.record_lifecycle_event(
                                slug, db_state["state"], current,
                                "manual frontmatter edit detected", TriggerSource.MANUAL_EDIT
                            )
                            report.lifecycle_synced += 1
                        elif not db_state:
                            await self._audit.set_page_state(slug, current, TriggerSource.LINT)
                    elif not db_state:
                        # frontmatter has no valid status — bootstrap as draft so the page
                        # is registered in page_states and visible to the lifecycle system
                        await self._audit.set_page_state(slug, LifecycleState.DRAFT, TriggerSource.LINT)

            except Exception as exc:
                _log.warning(
                    "lifecycle check failed for %s: %s", slug, exc
                )

        # Ghost-draft sweep: DB entries in 'draft' with no corresponding wiki file.
        # This happens when the server is restarted mid-ingest before the file is written.
        # Candidate pages (wiki/candidates/<slug>.md) are legitimately draft — skip them.
        if self._audit and promote_drafts:
            fs_slugs = set(slugs)
            candidates_dir = self._wiki_root / "wiki" / "candidates"
            all_states = await self._audit.get_all_page_states()
            for entry in all_states:
                slug = entry["slug"]
                if entry["state"] == LifecycleState.DRAFT and slug not in fs_slugs:
                    if (candidates_dir / f"{slug}.md").exists():
                        continue  # staged candidate — not a ghost
                    _log.warning(
                        "lifecycle ghost-draft: slug=%s has no wiki file — archiving "
                        "(ingest was interrupted before file was written)",
                        slug,
                    )
                    await self._audit.set_page_state(
                        slug, LifecycleState.ARCHIVED, TriggerSource.LINT
                    )
                    await self._audit.record_lifecycle_event(
                        slug, LifecycleState.DRAFT, LifecycleState.ARCHIVED,
                        "wiki file missing — ingest interrupted before file was written",
                        TriggerSource.LINT,
                    )
                    report.lifecycle_archived += 1
                    _auto_archived_slugs.append(slug)

        if self._audit and self._cfg:
            retention = getattr(getattr(self._cfg, "audit", None), "lifecycle_retention_days", 0)
            if retention > 0:
                from datetime import timedelta
                cutoff = (datetime.now(timezone.utc) - timedelta(days=retention)).isoformat()
                await self._audit.purge_lifecycle_events(before_date=cutoff)

        # Cascade: immediately clean [[slug]] refs for every page auto-archived above.
        # Called once per archived slug after the full loop so we avoid O(n²) store
        # scans (each cascade_archive call is O(n) — sequential is fine since they
        # are independent).
        for _slug in _auto_archived_slugs:
            _affected = await cascade_archive(
                _slug, self._store,
                audit_db=self._audit, trigger_source=TriggerSource.LINT,
            )
            report.dangling_links_removed += len(_affected)

    async def run(  # type: ignore[override]
        self,
        scope: str = "all",
        slug: Optional[str] = None,
        auto_resolve: bool = False,
        adversarial: bool = True,
        lifecycle: bool = True,
        check_url_availability: Optional[bool] = None,
        job_id: str = "system",
        keep_warnings: bool = False,
    ) -> LintReport:
        """Public entry point.

        Errors are not suppressed: callers access result attributes directly,
        so a ``None`` fallback would replace one exception with an
        ``AttributeError``.  Let errors propagate.
        """
        return await self._run(
            scope=scope, slug=slug, auto_resolve=auto_resolve,
            adversarial=adversarial, lifecycle=lifecycle,
            check_url_availability=check_url_availability, job_id=job_id,
            keep_warnings=keep_warnings,
        )

    def _safe_default(self) -> None:  # type: ignore[override]
        """Never reached — ``run()`` does not suppress errors."""
        return None

    async def _run(  # type: ignore[override]
        self,
        scope: str = "all",
        slug: Optional[str] = None,
        auto_resolve: bool = False,
        adversarial: bool = True,
        lifecycle: bool = True,
        check_url_availability: Optional[bool] = None,
        job_id: str = "system",
        keep_warnings: bool = False,
    ) -> LintReport:
        report = LintReport()

        # ── scoped single-page re-lint ────────────────────────────────────────────
        if scope == "slug":
            if not slug or slug in LINT_SKIP_SLUGS:
                return report
            page = self._store.read_page(slug)
            if page is None:
                return report
            if adversarial and self._adversarial_provider is not None:
                adv_warnings, adv_tokens, _ = await self._run_adversarial_pass([slug])
                report.tokens_used += adv_tokens
                if adv_warnings:
                    report.adversarial_warnings = adv_warnings
            # Re-read page after adversarial pass may have updated lint_warnings
            page = self._store.read_page(slug)
            if page and page.contradiction_note:
                report.contradictions_found = 1
            return report
        # ── end scoped re-lint ────────────────────────────────────────────────────

        slugs = self._store.list_pages()
        total_pages = len([s for s in slugs if s not in LINT_SKIP_SLUGS])

        if scope in ("all", "contradictions"):
            await self._emit_progress({
                "phase": "contradictions",
                "message": f"Checking contradictions ({total_pages} pages)...",
            })
            for slug in slugs:
                if slug in LINT_SKIP_SLUGS:
                    continue
                page = self._store.read_page(slug)
                if page and page.status == LifecycleState.CONTRADICTED:
                    # Clear stale inferred flags without an LLM call.
                    # "inferred" in the note means the ingest agent admitted it was
                    # guessing the target page from topic similarity — not a verified
                    # match.  If the page also has no adversarial warnings there is
                    # no real content problem, so the flag is stale and safe to clear.
                    note = page.contradiction_note or ""
                    if "inferred" in note.lower() and not page.lint_warnings:
                        page.status = LifecycleState.ACTIVE
                        page.contradiction_note = None
                        self._store.write_page(slug, page)
                        if self._search is not None:
                            self._search.invalidate_index() # type: ignore
                        report.contradictions_resolved += 1
                        if self._audit:
                            await self._audit.set_page_state(
                                slug, LifecycleState.ACTIVE, TriggerSource.LINT)
                            await self._audit.record_lifecycle_event(
                                slug, LifecycleState.CONTRADICTED, LifecycleState.ACTIVE,
                                "stale inferred contradiction note cleared by lint "
                                "— disputed claim was never confirmed on this page",
                                TriggerSource.LINT,
                                content_snapshot=page.content or None,
                            )
                            await self._audit.record_audit_event(
                                job_id, "stale_contradiction_cleared", {"slug": slug})
                        continue
                    if is_adversarial_hold(page.status, note, bool(page.lint_warnings)):
                        # Demoted by the adversarial gate, not by a source conflict:
                        # there is no disputed claim to resolve. Report it as an
                        # adversarial hold instead of a contradiction, so a
                        # contradiction the resolver just fixed does not appear to
                        # come back.
                        report.adversarial_held.append(slug)
                        _log.info(
                            "[lint] %s held in 'contradicted' by the adversarial gate "
                            "(%d warning(s)); no source conflict recorded",
                            slug, len(page.lint_warnings or []))
                        continue
                    report.contradictions_found += 1
                    if self._audit:
                        await self._audit.record_audit_event(
                            job_id, "contradiction_found", {"slug": slug})
                    if auto_resolve:
                        if await self._skip_resolve_for_gate(slug, page, report):
                            continue
                        note = page.contradiction_note or ""
                        prompt = (
                            "A wiki page has been flagged as contradicted by a new source.\n"
                            "Your job is to produce an updated page that is accurate given both sources.\n"
                            "Resolution strategy: rewrite the disputed claim to represent BOTH perspectives "
                            "accurately — do NOT pick a winner. If one source says X and another says Y, "
                            "present both with appropriate hedging (e.g. 'widely regarded as…, though some "
                            "historians argue…').\n"
                            "Only mark resolvable=false if the page itself should not exist, or the conflict "
                            "cannot be addressed through editorial nuance (e.g. the entire page is a fabrication).\n"
                            "Return ONLY valid JSON, no markdown fences:\n"
                            '{"resolvable": true|false, "reason": "one sentence explaining why or why not", '
                            '"resolution": "complete rewritten page content if resolvable, else empty string"}\n\n'
                            f"Contradiction note: {note}\n\n"
                            f"Current page content:\n{page.content[:2000]}"
                        )
                        resp = await self._provider.complete(
                            messages=[Message(role="user", content=prompt)],
                            temperature=0.0,
                        )
                        report.tokens_used += resp.total_tokens
                        try:
                            from synthadoc.agents.ingest_agent import _parse_json_response
                            decision = _parse_json_response(resp.text)
                        except Exception:
                            decision = {"resolvable": False, "reason": "auto-resolve returned unparseable output", "resolution": ""}
                        if decision.get("resolvable"):
                            page.status = LifecycleState.ACTIVE
                            page.contradiction_note = None
                            page.unresolved_note = None
                            resolution = decision.get("resolution", "").strip()
                            if resolution:
                                page.content = resolution
                            else:
                                page.content += f"\n\n**Auto-resolved:** {decision.get('reason', '')}"
                            self._store.write_page(slug, page)
                            if self._search is not None:
                                self._search.invalidate_index() # type: ignore
                            report.contradictions_resolved += 1
                            if self._audit:
                                resolve_reason = decision.get("reason", "contradiction auto-resolved by lint")
                                await self._audit.set_page_state(slug, LifecycleState.ACTIVE, TriggerSource.LINT)
                                await self._audit.record_lifecycle_event(
                                    slug, LifecycleState.CONTRADICTED, LifecycleState.ACTIVE,
                                    f"auto-resolved: {resolve_reason}", TriggerSource.LINT,
                                    content_snapshot=page.content or None,
                                )
                                await self._audit.record_audit_event(
                                    job_id, "auto_resolved", {"slug": slug})
                        else:
                            reason = decision.get("reason", "Could not determine a confident resolution.")
                            page.unresolved_note = reason
                            self._store.write_page(slug, page)
                            report.contradictions_unresolved.append({"slug": slug, "reason": reason})
                            if self._audit:
                                await self._audit.record_audit_event(
                                    job_id, "auto_resolve_failed", {"slug": slug, "reason": reason})

        if scope in ("all", "orphans"):
            await self._emit_progress({"phase": "orphans", "message": "Checking orphans and dangling links..."})
            report.dangling_links_removed = self._clean_dangling_links(slugs)
            slugs = self._store.list_pages()  # re-read after deletions
            report.orphan_slugs = self._find_orphans(slugs)
            orphan_set = set(report.orphan_slugs)
            for slug in slugs:
                page = self._store.read_page(slug)
                if page and page.orphan != (slug in orphan_set):
                    page.orphan = slug in orphan_set
                    self._store.write_page(slug, page)

        # Check 5: citation validation (pure regex + file-stat, no LLM)
        if scope == "all":
            await self._emit_progress({"phase": "citations", "message": "Checking citations..."})
            wiki_root = self._store._root.parent
            extracted_dir = wiki_root / ".synthadoc" / "extracted"
            _lint_slugs = [s for s in slugs if s not in LINT_SKIP_SLUGS]
            # Shared function excludes archived pages by default.
            broken_by_slug = find_broken_citation_refs(
                self._store, extracted_dir, slugs=_lint_slugs
            )
            for slug, issues in broken_by_slug.items():
                for issue in issues:
                    report.citation_issues.append(issue)
                    if self._audit:
                        await self._audit.record_audit_event(
                            job_id, "citation_validation_failed", issue,
                        )

            # Check 5b + 6: per-page warnings (archived pages excluded inline).
            for slug in _lint_slugs:
                page = self._store.read_page(slug)
                if not page or page.status == LifecycleState.ARCHIVED:
                    continue
                # Check 6: truncated source warnings
                truncation_warnings = self._check_truncated_sources(slug, page)
                for warning in truncation_warnings:
                    report.warnings.append(warning)

                # Check 5b: citation presence warning
                if not _has_citations(page):
                    word_count = len((page.content or "").split())
                    if word_count >= _CITATION_MIN_WORDS:
                        warn = (
                            f"Page '{slug}' has {word_count} words but no citations — "
                            "the configured model may not support the ^[filename:L-L] format"
                        )
                        report.warnings.append(warn)
                        if self._audit:
                            await self._audit.record_audit_event(
                                job_id,
                                "citation_presence_warning",
                                {"slug": slug, "word_count": word_count},
                            )

        # adversarial pass — runs only on full scope; default on
        if scope == "all":
            if adversarial:
                await self._emit_progress({
                    "phase": "adversarial",
                    "done": 0,
                    "total": total_pages,
                    "message": f"Adversarial review: 0/{total_pages} pages",
                })
                # slugs was re-read after dangling-link cleanup — use the up-to-date list
                adv_warnings, adv_tokens, adv_demotions = await self._run_adversarial_pass(slugs)
                report.adversarial_warnings = adv_warnings
                report.tokens_used += adv_tokens
                report.adversarial_demotions = adv_demotions
            elif not keep_warnings:
                # --no-adversarial: clear stale lint_warnings from all pages
                self._clear_warnings(slugs)

        if scope == "all":
            await self._emit_progress({"phase": "content_health", "message": "Scanning content health..."})
            self._run_content_health_scan(slugs)

        if scope in ("all", "stale") and lifecycle:
            await self._emit_progress({"phase": "lifecycle", "message": "Running lifecycle checks..."})
            _check_urls = (
                check_url_availability
                if check_url_availability is not None
                else getattr(getattr(self._cfg, "lint", None), "check_url_availability", False)
            )
            _url_staleness = getattr(getattr(self._cfg, "audit", None), "url_staleness_days", 0)
            await self._run_lifecycle_checks(
                slugs, report, _check_urls, _url_staleness,
                promote_drafts=(scope == "all"),
            )

        if scope == "all" and self._audit:
            await self._emit_progress({"phase": "graph", "message": "Building knowledge graph..."})
            try:
                nodes, edges = self._build_graph()
                await self._audit.write_graph(nodes, edges)
            except Exception as exc:
                _log.warning("[graph] build failed during lint, skipping: %s", exc)

        self._log.log_lint(resolved=report.contradictions_resolved, # type: ignore
                           flagged=report.contradictions_found - report.contradictions_resolved,
                           orphans=len(report.orphan_slugs),
                           dangling_removed=report.dangling_links_removed)
        if self._audit:
            try:
                await self._audit.record_lint_run(
                    dangling_removed=report.dangling_links_removed,
                    orphans=len(report.orphan_slugs),
                    contradictions_resolved=report.contradictions_resolved,
                    contradictions_flagged=report.contradictions_found - report.contradictions_resolved,
                )
            except Exception:
                pass
        return report
