# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Sensitive-data detection and masking for wiki pages.

Usage
-----
scanner = SensitiveScanner(config.security)
matches = scanner.scan_page(slug, content)          # pure text scan
masked_content, lines_changed = scanner.mask_page(slug, content, matches)
"""
from __future__ import annotations

import enum
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from synthadoc.config import SecurityConfig
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import SourceRef, WikiStorage

logger = logging.getLogger(__name__)


class SensitiveDataType(str, enum.Enum):
    """Built-in sensitive data categories.

    Extensible without code changes: users add custom patterns via
    ``[[security.custom_patterns]]`` in config.toml; those matches
    surface with type ``CUSTOM`` and the user-supplied pattern name.
    """
    API_KEY = "api_key"
    EMAIL = "email"
    PHONE = "phone"
    SSN = "ssn"
    CREDIT_CARD = "credit_card"
    GENERIC_SECRET = "generic_secret"
    CUSTOM = "custom"


@dataclass(frozen=True)
class ScanMatch:
    """One detected sensitive-data occurrence.

    Attributes
    ----------
    slug:
        Wiki page slug containing the match.
    line_no:
        1-indexed line number.
    data_type:
        Category of sensitive data detected.
    pattern_name:
        Canonical name of the pattern that fired
        (e.g. ``"api_key"`` or a user-defined custom name).
    """
    slug: str
    line_no: int
    data_type: SensitiveDataType
    pattern_name: str


# ---------------------------------------------------------------------------
# Built-in pattern table
# Each entry: (SensitiveDataType, compiled_regex, replacement_template)
# Replacement template uses re.sub() syntax:
#   - Literal "[REDACTED]" for patterns with no capture groups
#   - Backreference strings (r"\1\2[REDACTED]\3") to preserve key names
# ---------------------------------------------------------------------------

_BUILT_IN_PATTERNS: list[tuple[SensitiveDataType, re.Pattern, str]] = [
    (
        SensitiveDataType.API_KEY,
        re.compile(
            r'(?i)(api[_-]?key|apikey|api[_-]?token)'   # group 1: key name
            r'(\s*[:=]\s*)'                               # group 2: separator
            r'(["\']?)([A-Za-z0-9_\-]{20,})\3'          # group 3: optional quote; group 4: value
        ),
        r'\1\2\3[REDACTED]\3',
    ),
    (
        SensitiveDataType.EMAIL,
        re.compile(r'\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b'),
        '[REDACTED]',
    ),
    (
        SensitiveDataType.PHONE,
        re.compile(
            r'\b(?:\+?1[\s.\-]?)?\(?[0-9]{3}\)?[\s.\-][0-9]{3}[\s.\-][0-9]{4}\b'
        ),
        '[REDACTED]',
    ),
    (
        SensitiveDataType.SSN,
        re.compile(
            r'\b(?!000|666|9\d{2})\d{3}[-\s]?(?!00)\d{2}[-\s]?(?!0000)\d{4}\b'
        ),
        '[REDACTED]',
    ),
    (
        SensitiveDataType.CREDIT_CARD,
        re.compile(
            # Matches card numbers written as consecutive digits OR with a
            # single space or dash between each 4-digit group (the common
            # human-readable format, e.g. "4532 0151 2345 6789").
            # Separator must be consistent: all spaces or all dashes, not mixed.
            r'\b(?:'
            r'4[0-9]{3}(?:[ \-]?[0-9]{4}){3}'              # Visa (16 digits)
            r'|4[0-9]{3}(?:[ \-]?[0-9]{4}){2}(?:[ \-]?[0-9]{1,3})?'  # Visa 13
            r'|5[1-5][0-9]{2}(?:[ \-]?[0-9]{4}){3}'        # MasterCard
            r'|3[47][0-9]{2}[ \-]?[0-9]{6}[ \-]?[0-9]{5}'  # Amex (15 digits)
            r'|6(?:011|5[0-9]{2})(?:[ \-]?[0-9]{4}){3}'    # Discover
            r')\b'
        ),
        '[REDACTED]',
    ),
    (
        SensitiveDataType.GENERIC_SECRET,
        re.compile(
            r'(?i)(secret|password|passwd|pwd|token)'  # group 1: key name
            r'(\s*[:=]\s*)'                            # group 2: separator
            r'(["\']?)(?!\[REDACTED\])([^\s"\']{8,})\3'  # group 3: quote; group 4: value
            #           ^^^^^^^^^^^^^^ skip lines already masked by a prior pass
        ),
        r'\1\2\3[REDACTED]\3',
    ),
]


class SensitiveScanner:
    """Detect and mask sensitive data in wiki page content.

    Patterns are applied to individual lines so line numbers are
    accurately reported. The class is pure (no I/O): callers supply
    the content string and receive structured results.

    Parameters
    ----------
    security_config:
        The ``SecurityConfig`` instance from the loaded wiki config.
        Custom patterns defined there are compiled at construction time.
    """

    def __init__(self, security_config: "SecurityConfig") -> None:
        self._custom: list[tuple[str, re.Pattern]] = []
        for p in security_config.custom_patterns:
            flags = re.IGNORECASE if p.get("flags", "").lower() == "i" else 0
            # Raises re.error on invalid pattern — let it propagate at init time
            compiled = re.compile(p["pattern"], flags)
            self._custom.append((p["name"], compiled))

    def scan_page(self, slug: str, content: str) -> list[ScanMatch]:
        """Return one ScanMatch per (line, pattern) hit in *content*.

        Sensitive values are NEVER included in the returned objects.
        Each ScanMatch records only slug, 1-indexed line number, data
        type, and pattern name.
        """
        matches: list[ScanMatch] = []
        seen: set[tuple[int, str]] = set()  # (line_no, pattern_name) dedup

        for line_no, line in enumerate(content.splitlines(), start=1):
            for data_type, pattern, _ in _BUILT_IN_PATTERNS:
                if pattern.search(line):
                    key = (line_no, data_type.value)
                    if key not in seen:
                        seen.add(key)
                        matches.append(ScanMatch(
                            slug=slug,
                            line_no=line_no,
                            data_type=data_type,
                            pattern_name=data_type.value,
                        ))
            for name, pattern in self._custom:
                if pattern.search(line):
                    key = (line_no, name)
                    if key not in seen:
                        seen.add(key)
                        matches.append(ScanMatch(
                            slug=slug,
                            line_no=line_no,
                            data_type=SensitiveDataType.CUSTOM,
                            pattern_name=name,
                        ))
        return matches

    def mask_page(
        self,
        slug: str,
        content: str,
        matches: list[ScanMatch],
    ) -> tuple[str, int]:
        """Apply [REDACTED] substitutions to all matched lines.

        Parameters
        ----------
        slug:
            Wiki page slug (used only for future extensibility / logging).
        content:
            Full page content string (may include YAML frontmatter).
        matches:
            Output of a prior ``scan_page()`` call on this content.

        Returns
        -------
        tuple[str, int]
            ``(masked_content, lines_changed)`` where *lines_changed* is
            the count of lines that were actually modified.
        """
        if not matches:
            return content, 0

        match_line_nos = {m.line_no for m in matches}
        lines = content.splitlines(keepends=True)
        changed = 0

        for i in range(len(lines)):
            line_no = i + 1
            if line_no not in match_line_nos:
                continue
            new_line = lines[i]
            for _, pattern, repl in _BUILT_IN_PATTERNS:
                new_line = pattern.sub(repl, new_line)
            for _, pattern in self._custom:
                new_line = pattern.sub("[REDACTED]", new_line)
            if new_line != lines[i]:
                lines[i] = new_line
                changed += 1

        return "".join(lines), changed


@dataclass
class RetractResult:
    """Tally of everything masked by one ``apply_retract()`` call."""
    pages_masked: int = 0
    lines_changed: int = 0
    snapshots_masked: int = 0
    citations_masked: int = 0
    sidecars_masked: int = 0


def _text_names(sources: list["SourceRef"], page_text: str) -> set[str]:
    """File stems that may hold the extracted text of a page's sources.

    A local file is saved under its own name. A URL is saved under a name built from its
    address, or one its skill chose, which only the page's citations record.
    """
    from synthadoc.agents.citations import CITATION_RE
    from synthadoc.agents.ingest_agent import _url_sidecar_name
    from synthadoc.agents.lint_agent import _citation_source_names
    from synthadoc.core.source_names import with_url_suffix

    names = {m.group(1) for m in CITATION_RE.finditer(page_text)}
    for src in sources:
        names |= _citation_source_names(src.file)
        if "://" in src.file:
            saved = _url_sidecar_name(src.file)   # shortened when the address is long
            names |= {saved, with_url_suffix(saved, src.file)}
    return {Path(name).stem for name in names}


async def _mask_sidecars_for_sources(
    wiki_root: Path,
    sources: list["SourceRef"],
    scanner: SensitiveScanner,
    page_text: str = "",
) -> int:
    """Mask the ``.synthadoc/extracted/*.txt`` files of *sources* and of *page_text*'s citations.

    Returns the number of files that had redactions applied. Names with no
    file (never ingested, or already cleaned up) are silently skipped.
    """
    extracted_dir = wiki_root / ".synthadoc" / "extracted"
    return sum(_mask_text_file(extracted_dir / f"{stem}.txt", scanner)
               for stem in _text_names(sources, page_text))


def _mask_text_file(path: Path, scanner: SensitiveScanner) -> bool:
    """Mask one extracted-text file. True when something was redacted."""
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    matches = scanner.scan_page(path.stem, text)
    if not matches:
        return False
    new_text, lines_changed = scanner.mask_page(path.stem, text, matches)
    if lines_changed == 0:
        return False
    path.write_text(new_text, encoding="utf-8", newline="\n")
    return True


async def _mask_historical_artifacts(
    store: "WikiStorage", audit_db: "AuditDB", wiki_root: Path,
    scanner: "SensitiveScanner", slug: str,
    sources: "list[SourceRef] | None" = None,
) -> tuple[int, int, int]:
    """Mask slug's snapshots, citations, and sidecar(s) regardless of whether its
    current page body still matches. Sidecar step is skipped if there's no page
    and no sources were passed in.

    *sources* lets a caller that already holds the page's PRE-mask sources (because
    it is about to rewrite — or just rewrote — the page's raw text itself) pass
    them in directly, instead of this function re-reading the page via
    store.read_page(). That matters because a caller who writes the masked page
    before calling this would otherwise have this function re-read the
    ALREADY-masked page, which could see a corrupted sources[].file path if the
    masking pass happened to touch that frontmatter field itself (e.g. a source
    filename whose digits coincidentally match a sensitive-data pattern). When
    *sources* is omitted, it's derived fresh via store.read_page(slug), which is
    correct for callers (the backfill paths) that never rewrite the page
    themselves, so there's no corruption risk for them to guard against.
    """
    snapshots_masked = await audit_db.mask_content_snapshots(slug, scanner)
    citations_masked = await audit_db.mask_claim_citations(slug, scanner)
    page = store.read_page(slug)
    if sources is None:
        sources = page.sources if page is not None else None
    sidecars_masked = 0
    if sources is not None:
        sidecars_masked = await _mask_sidecars_for_sources(
            wiki_root, sources, scanner, page.content if page is not None else "")
    return snapshots_masked, citations_masked, sidecars_masked


async def _backfill_slugs(
    store: "WikiStorage", audit_db: "AuditDB", wiki_root: Path,
    scanner: "SensitiveScanner", slugs: list[str],
) -> tuple[int, int, int, int]:
    """Mask historical artifacts for every slug in *slugs*, isolating each
    slug's failure from the rest so one bad slug (e.g. a non-UTF-8 sidecar)
    doesn't block progress on every other slug. Returns
    (total_snapshots_masked, total_citations_masked, total_sidecars_masked,
    failed_count).

    Shared by the manual ``synthadoc retract backfill`` command and the
    automatic one-time startup backfill (_run_retract_backfill_once).
    """
    total_snaps = total_cites = total_sidecars = 0
    failed_count = 0
    for slug in slugs:
        try:
            snaps, cites, sidecars = await _mask_historical_artifacts(
                store, audit_db, wiki_root, scanner, slug,
            )
        except Exception as exc:
            logger.warning(
                "[retract] backfill: failed to mask historical artifacts "
                "for %s: %s — skipping (re-run 'synthadoc retract backfill' to retry)",
                slug, exc,
            )
            failed_count += 1
            continue
        total_snaps += snaps
        total_cites += cites
        total_sidecars += sidecars
    return total_snaps, total_cites, total_sidecars, failed_count


async def _run_retract_backfill_once(
    store: "WikiStorage", audit_db: "AuditDB", wiki_root: Path,
    security_config: "SecurityConfig",
) -> None:
    """Called once at server startup (guarded by the caller checking
    has_retract_backfill_run() first). Masks historical artifacts for every slug
    ever retracted, then records the marker so it never runs again.

    Takes the raw ``SecurityConfig`` (not an already-built ``SensitiveScanner``)
    and constructs the scanner itself, inside the try/except below — a wiki with
    a malformed ``custom_patterns`` entry raises at scanner-construction time
    (``re.error`` / ``KeyError``), and that must be caught right alongside every
    other backfill failure rather than propagating out of this function.

    Runs as a detached asyncio.Task the caller never awaits, so any exception
    raised here is caught and logged rather than left to surface only as an
    "exception was never retrieved" warning at garbage-collection time — and,
    before this task was wired into server startup at all, so it never crashes
    the caller's event loop.

    Per-slug failures are isolated by _backfill_slugs(): a failing slug is
    logged and skipped, and the marker IS still recorded once every slug has
    been processed. Such failures are often deterministic (e.g. a non-UTF-8
    sidecar), so leaving the marker unset would make every future restart hit
    the same slug and never complete; recovery for that slug is a manual
    ``synthadoc retract backfill`` re-run (itself per-slug resilient, so safe to
    repeat). Only a failure outside the per-slug loop (scanner construction,
    listing slugs, writing the marker) leaves the marker unrecorded, so the
    next server restart retries the whole backfill. The final marker-write and
    completion log also live inside this same try/except, so a failure there
    (e.g. a transient DB error) is caught and logged too, instead of escaping
    uncaught.
    """
    try:
        scanner = SensitiveScanner(security_config)
        slugs = await audit_db.list_retracted_slugs()
        if not slugs:
            await audit_db.record_retract_backfill_completed()
            return
        logger.info(
            "[retract] one-time backfill: masking historical artifacts for %d "
            "previously-retracted page(s)...", len(slugs),
        )
        total_snaps, total_cites, total_sidecars, failed_count = await _backfill_slugs(
            store, audit_db, wiki_root, scanner, slugs,
        )
        await audit_db.record_retract_backfill_completed()
        logger.info(
            "[retract] backfill complete: %d snapshot(s), %d citation(s), %d sidecar(s) "
            "redacted across %d page(s)%s",
            total_snaps, total_cites, total_sidecars, len(slugs),
            f" ({failed_count} failed, see logs — re-run 'synthadoc retract backfill' "
            "to retry)" if failed_count else "",
        )
    except Exception:
        logger.exception(
            "[retract] backfill failed — will retry at next server startup"
        )
        return


async def apply_retract(
    store: "WikiStorage",
    audit_db: "AuditDB",
    wiki_root: Path,
    scanner: SensitiveScanner,
    slugs: list[str],
) -> RetractResult:
    """Mask every leak path for each slug in *slugs* whose current page file
    (frontmatter and body) still matches a sensitive-data pattern: the page
    itself, its lifecycle snapshots, its claim citations, and the ingest
    sidecar(s) named by its sources.

    The page is scanned and masked as raw on-disk text, not via
    read_page()/write_page(): read_page() strips the frontmatter off
    ``page.content`` (so a value in e.g. ``resource`` would never be scanned),
    and write_page() rebuilds the frontmatter from modeled fields only (so an
    unmodeled key would be dropped). Only the matched substrings change.

    A slug with no match (including a missing page, or a page already fully
    redacted) contributes nothing to the result — this makes repeated calls
    idempotent. Never calls wiki_changed() — callers decide whether to
    invalidate any caches based on the returned counts.
    """
    result = RetractResult()
    for slug in slugs:
        raw = store.read_raw_text(slug)
        if raw is None:
            continue
        matches = scanner.scan_page(slug, raw)
        if not matches:
            continue
        masked, lines_changed = scanner.mask_page(slug, raw, matches)
        if lines_changed == 0:
            continue
        # Capture sources before write_raw_text can corrupt sources[].file
        # (the mask may rewrite that frontmatter value; see _mask_historical_artifacts).
        page_before_mask = store.read_page(slug)
        store.write_raw_text(slug, masked)
        result.pages_masked += 1
        result.lines_changed += lines_changed

        # Record the retract event as soon as the page itself is masked,
        # before attempting the secondary artifacts below. This way, even if
        # masking the snapshots/citations/sidecars fails for this slug, the
        # slug is already visible to list_retracted_slugs(), so a manual
        # 'synthadoc retract backfill' re-run can retry those artifacts
        # instead of the leak being silently and permanently left in
        # historical artifacts.
        pattern_names = list({m.pattern_name for m in matches})
        await audit_db.record_retract_event(
            slug=slug, matches_count=len(matches), pattern_names=pattern_names, applied=True,
        )

        try:
            snaps, cites, sidecars = await _mask_historical_artifacts(
                store, audit_db, wiki_root, scanner, slug,
                sources=page_before_mask.sources if page_before_mask is not None else None,
            )
            result.snapshots_masked += snaps
            result.citations_masked += cites
            result.sidecars_masked += sidecars
        except Exception as exc:
            logger.warning(
                "[retract] page %s masked, but masking its historical artifacts "
                "failed: %s — re-run 'synthadoc retract backfill' to retry",
                slug, exc,
            )
            continue
    return result


async def apply_retract_candidates(
    audit_db: "AuditDB",
    wiki_root: Path,
    scanner: SensitiveScanner,
    slugs: list[str],
) -> RetractResult:
    """Mask staged pages under ``wiki/candidates/`` (and the sidecars their sources name).

    Staged pages are never replaced by a live page of the same slug, so they are
    addressed by file, not through WikiStorage. Only the matched substrings change;
    the page stays staged (nothing is promoted or discarded). Staged pages have no
    lifecycle snapshots or claim citations, so only the page and its sidecars are
    masked. A slug that is not a plain file name, a missing page, or a clean page
    contributes nothing, which keeps repeated calls idempotent.
    """
    from synthadoc.core import pending_sources
    from synthadoc.storage.wiki import SourceRef, WikiStorage
    from synthadoc.utils import load_yaml, split_frontmatter

    result = RetractResult()
    folder = wiki_root / "wiki" / "candidates"
    if not folder.is_dir():   # WikiStorage creates its folder; do not create an empty one
        return result
    # WikiStorage turns a slug into a path only through its confinement check (no
    # separators, real path inside the folder), so no path is built here from input.
    store = WikiStorage(folder)
    for slug in slugs:
        try:
            raw = store.read_raw_text(slug)
        except PermissionError:
            continue
        if raw is None:
            continue
        # Text a refresh is holding for this page; it can carry what the page does not.
        held = pending_sources.folder_for(wiki_root, slug)
        result.sidecars_masked += sum(_mask_text_file(f, scanner) for f in held.glob("*.txt"))
        matches = scanner.scan_page(slug, raw)
        if not matches:
            continue
        # Sources come from the page as it was BEFORE masking (the mask may rewrite
        # a source file name that happens to look sensitive).
        try:
            parts = split_frontmatter(raw)
            meta = (load_yaml(parts[0]) if parts else {}) or {}
            sources = [SourceRef(file=str(s["file"]), hash="", size=0, ingested="")
                       for s in (meta.get("sources") or []) if isinstance(s, dict) and s.get("file")]
        except Exception:
            sources = []
        masked, lines_changed = scanner.mask_page(slug, raw, matches)
        if lines_changed == 0:
            continue
        store.write_raw_text(slug, masked)
        result.pages_masked += 1
        result.lines_changed += lines_changed
        await audit_db.record_retract_event(
            slug=f"candidates/{slug}", matches_count=len(matches),
            pattern_names=list({m.pattern_name for m in matches}), applied=True,
        )
        result.sidecars_masked += await _mask_sidecars_for_sources(wiki_root, sources, scanner, raw)
    return result
