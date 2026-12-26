# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from synthadoc.agents._base import BaseAgent
from synthadoc.agents.citations import CITATION_RE as _CITATION_RE, MALFORMED_CITE_RE as _MALFORMED_CITE_RE
from synthadoc.agents.content_health_fixes import dropped_sentences, merge_duplicate_sections
from synthadoc.agents.content_health_scanner import (
    _section_spans,
    _strip_code_blocks,
    section_headings,
)
from synthadoc.agents.search_decompose_agent import SearchDecomposeAgent
from synthadoc.agents.skill_agent import SkillAgent
from synthadoc.core.cache import CACHE_VERSION, CacheManager, make_cache_key
from synthadoc.agents.source_refresh import content_digest, refresh_listing_pages
from synthadoc.core.source_names import claim_name
from synthadoc.core.source_guard import REFUSAL as _PROTECTED_REFUSAL, is_protected_source
from synthadoc.core.url_policy import url_policy_from_config
from synthadoc.providers.base import LLMProvider, Message
from synthadoc.security.ssrf import UrlPolicy, make_fetcher
from synthadoc.storage.log import AuditDB, LogWriter
from synthadoc.storage.search import HybridSearch
from synthadoc.storage.wiki import SourceRef, WikiPage, WikiStorage, LifecycleState, is_url, TriggerSource, portable_source_path
from synthadoc.utils import read_text_retry, split_frontmatter
from synthadoc.skills.web_search.scripts.main import _INTENT_RE as _WEB_INTENT_RE
from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
from synthadoc.core.sanitizer import sanitize as _sanitize_source

logger = logging.getLogger(__name__)


@dataclass
class IngestResult:
    source: str
    pages_created: list[str] = field(default_factory=list)
    pages_updated: list[str] = field(default_factory=list)
    pages_flagged: list[str] = field(default_factory=list)
    pages_staged: list[str] = field(default_factory=list)  # subset of created/updated now in candidates/
    child_sources: list[str] = field(default_factory=list)
    tokens_used: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    cache_hits: int = 0
    skipped: bool = False
    skip_reason: str = ""
    # Refresh only: per page, the sentences the candidate no longer has, for the reviewer.
    removed_sentences: dict[str, list[str]] = field(default_factory=dict)


_ANALYSIS_PROMPT = (
    "Analyse the source text below. Return ONLY valid JSON with no markdown fences:\n"
    '{"entities": [...], "tags": [...], "summary": "One to three sentences describing '
    'the main topic, key claims, and relevance.", '
    '"type": "concept|person|technology|event|organization|location|product", "relevant": true}\n\n'
    "Keep entities and tags under 10 items each.\n"
    'For "type", pick exactly one label: "person" for individuals, "organization" for companies/institutions, '
    '"technology" for tools/systems/algorithms/standards, "event" for occurrences, '
    '"location" for places, "product" for commercial products, "concept" for abstract ideas (default).\n\n'
)

_ENTITY_PROMPT = (
    "Extract key entities, concepts, and tags from the text below.\n"
    "Return ONLY valid JSON: {\"entities\": [...], \"concepts\": [...], \"tags\": [...]}\n"
    "Keep each list under 10 items.\n\n"
)

_DECISION_PROMPT = (
    "You maintain a knowledge wiki. Decide how to handle a new source document.\n"
    "Return ONLY valid JSON - no markdown fences, no explanation.\n\n"
    "First write a 'reasoning' field explaining your decision, then set 'action'.\n\n"
    "WIKILINKS: Whenever you write page content (update_content or page_content), cross-reference\n"
    "related topics using [[slug]] notation where slug matches a page listed below.\n"
    "Example: 'Turing worked at [[bletchley-park]] on the [[enigma]] cipher.'\n"
    "Only link to pages that actually exist in the wiki (slugs shown below).\n\n"
    "Decision rules (apply in this order):\n\n"
    "RULE 1 — FLAG: If the new source DISPUTES or ARGUES AGAINST a factual claim in an existing page,\n"
    "use action='flag'. This includes academic debates, alternative historical interpretations,\n"
    "or sources that explicitly say an existing claim is wrong or a myth.\n"
    "Example: page says 'A-0 was the first compiler' + source says 'A-0 was a loader, not a compiler'\n"
    "-> action='flag', target=the slug of the page whose claim is disputed\n\n"
    "RULE 1b — ACTIVE PAGE PROTECTION: A page with status='active' has been human-reviewed and is\n"
    "authoritative. Treat its existing facts as correct. If the source gives a DIFFERENT value,\n"
    "date, formula, or conclusion for something the active page already states — even if the source\n"
    "seems more recent — use action='flag', not action='update'. Only use action='update' on an\n"
    "active page when the source adds a section on a topic the page does not yet mention at all.\n\n"
    "RULE 2 — UPDATE: If the source adds new information about a subject ALREADY covered by an existing page,\n"
    "and there is no factual dispute, use action='update'.\n"
    "-> action='update', target=slug of page to extend,\n"
    "   update_content=new ## section(s) to append (use [[slug]] links to related pages)\n"
    "   HEADINGS: each page below lists its existing ## sections. If the new information belongs\n"
    "   to one of them, start that part with the SAME heading, copied exactly — it is merged into\n"
    "   the existing section. Only write a new heading for a sub-topic the page does not cover.\n"
    "   Never write a variant of an existing heading (e.g. 'First AI Winter (mid-1970s)' when\n"
    "   'First AI Winter (1974–1980)' exists).\n\n"
    "RULE 2b — ENTITY PROFILE MUST CREATE: If the source is primarily a profile, case study, or\n"
    "comprehensive overview of ONE specific named entity — a company (with financials, team, products),\n"
    "a person (biography, career), a product, or an organization — always use action='create' with the\n"
    "entity's name as the slug, even if a thematically related page already exists.\n"
    "Do NOT merge entity-specific data (revenue, EBITDA, headcount, management team, org structure)\n"
    "into a broad thematic or market-level page.\n"
    "Example: a company profile covering revenue, EBITDA, employees, management, and products\n"
    "-> action='create', new_slug='company-name', NOT action='update' on a market analysis page.\n\n"
    "RULE 3 — CREATE: ONLY if the source covers a subject not in any existing page.\n"
    "-> action='create', new_slug=meaningful_topic_slug (e.g. 'history-of-computing', NOT 'watch' or URL path segments),\n"
    "   page_content=full synthesized Markdown body (# Title + paragraphs with [[slug]] links)\n\n"
    'Return: {{"reasoning":"...","action":"...","target":"","new_slug":"","update_content":"","page_content":""}}\n\n'
    "Existing wiki pages (top matches):\n{pages}\n\n"
    "New source:\n{source_text}\n\n"
    "Detected entities: {entities}"
)

_OVERVIEW_PROMPT = (
    "Write a 2-paragraph overview of a knowledge wiki based on the page titles and "
    "excerpts below.\n"
    "First paragraph: what topics this wiki covers.\n"
    "Second paragraph: key themes and concepts found.\n"
    "Keep it under 200 words. Plain text only — no markdown headings.\n"
    "Return ONLY the two paragraphs. Do NOT write any reasoning, thinking, or "
    "explanation before or after them.\n\n"
    "Pages:\n{pages}"
)

CITATION_PASS4_CACHE_VERSION = "v4"  # bumped: total_lines ceiling in prompt + post-processing clamp

_OVERVIEW_SYSTEM_SLUGS = frozenset({"overview", "index", "dashboard", "log"})


def _overview_mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:                  # replaced or deleted while the folder was being listed
        return 0.0


def _overview_page_context(pages: list[Path], wiki_dir: Path) -> list[str]:
    """One ``- slug: first 200 characters`` line per page. Blocking; run it in a thread.

    A page that cannot be read (locked for longer than the retry, or deleted meanwhile) is
    left out of the overview's context, with a warning: the overview is a summary of the
    ten newest pages, so one missing page must not cost the whole refresh."""
    lines: list[str] = []
    for p in pages:
        try:
            text = read_text_retry(p, wiki_dir)
        except OSError as exc:
            logger.warning("overview: leaving %s out, it could not be read (%s)", p.stem, exc)
            continue
        lines.append(f"- {p.stem}: {text[:200].replace(chr(10), ' ')}")
    return lines


async def _regenerate_overview(wiki_dir: Path, provider: "LLMProvider") -> None:
    """Regenerate wiki/overview.md from the 10 most-recently-modified content pages.

    Standalone so both IngestAgent._update_overview() and
    Orchestrator.refresh_overview() can call it without duplicating logic.
    """
    pages = sorted(
        [p for p in wiki_dir.glob("*.md") if p.stem not in _OVERVIEW_SYSTEM_SLUGS],
        key=_overview_mtime,
        reverse=True,
    )[:10]
    if not pages:
        return
    # Read off the event loop: a page being rewritten at this moment (a link pass, an ingest)
    # makes the read retry for a fraction of a second on Windows.
    page_ctx = await asyncio.to_thread(_overview_page_context, pages, wiki_dir)
    if not page_ctx:
        return
    resp = await provider.complete(
        messages=[Message(role="user",
                          content=_OVERVIEW_PROMPT.format(pages="\n".join(page_ctx)))],
        temperature=0.3,
        max_tokens=1024,
    )
    _today = date.today().isoformat()
    content = (
        f"---\ntitle: Wiki Overview\nstatus: active\nconfidence: high\n"
        f"created: '{_today}'\nupdated: {_today}\n---\n\n"
        f"# Wiki Overview\n\n{resp.text.strip()}\n"
    )
    (wiki_dir / "overview.md").write_text(content, encoding="utf-8", newline="\n")
ANALYSIS_CACHE_VERSION = "v2"  # bumped to include OKF type field
DECISION_CACHE_VERSION = "v3"  # bumped to add entity-profile must-create rule (RULE 2b)
_CITATION_EXCERPT_LEN = 100
_MAX_CITATION_LINES = 400
_MAX_CITE_LEN_RATIO = 0.8
_CITATION_MAX_TOKENS = 8192   # output cap for citation pass — large enough for long transcript sections

_CODE_BLOCK_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_BOLD_BULLET_NUM_RE = re.compile(
    r"^\s*[-*+]\s+\*\*([^*]+)\*\*\s*[—–-]\s*(.+)$", re.MULTILINE
)
_FORMULA_LINE_RE = re.compile(
    r"^[A-Za-z_]\w*(?:\s+\w+)?\s*=\s*[^\n]{5,80}$", re.MULTILINE
)
_MAX_CONTEXT_HEADINGS = 40  # ## headings listed per candidate page in the decision prompt
_KEY_DATA_MIN_ITEMS = 1  # only append section when at least this many items found

# Matches any ^[filename:spec] where spec is not already a canonical N-N range.
_NONCANONICAL_CITE_RE = re.compile(r'\^\[([^:\]]+):([^\]]+)\]')


def _normalize_citation_markers(text: str) -> str:
    """Normalize LLM-emitted citation variants to canonical ^[file:N-N] format.

    LLMs frequently produce ^[file:42] for single-line references and
    ^[file:12,16-21] for multi-range references; neither matches CITATION_RE.
    Single-line → ^[file:42-42].  Multi-range/comma → ^[file:first-last].
    Already-canonical ^[file:N-N] markers pass through unchanged.
    """
    def _fix(m: re.Match) -> str:
        filename, spec = m.group(1), m.group(2)
        if re.fullmatch(r'\d+-\d+', spec):
            return m.group(0)
        if re.fullmatch(r'\d+', spec):
            return f"^[{filename}:{spec}-{spec}]"
        nums = [int(n) for n in re.findall(r'\d+', spec)]
        if len(nums) >= 2:
            return f"^[{filename}:{nums[0]}-{nums[-1]}]"
        if len(nums) == 1:
            return f"^[{filename}:{nums[0]}-{nums[0]}]"
        return m.group(0)

    return _NONCANONICAL_CITE_RE.sub(_fix, text)


def _scrub_source_citations(content: str, filename: str, source_text: str) -> str:
    """Remove or clamp ^[filename:start-end] markers in *content* that exceed the
    actual line count of *source_text*.

    Called on existing page content before appending a new update section so that
    stale out-of-range citations left by previous reingests are cleaned up.
    """
    total_lines = len(source_text.splitlines())
    fname_lower = filename.lower()

    def _fix(m: re.Match) -> str:
        if m.group(1).lower() != fname_lower:
            return m.group(0)
        start, end = int(m.group(2)), int(m.group(3))
        if start > total_lines:
            return ""
        if end > total_lines:
            return f"^[{m.group(1)}:{start}-{total_lines}]"
        return m.group(0)

    return _CITATION_RE.sub(_fix, content)


_CITATION_PROMPT = (
    "You are a citation annotator. Given a wiki page section and the source text it was "
    "compiled from, insert a citation marker at the END of each paragraph that makes a "
    "substantive claim traceable to the source.\n\n"
    "Citation format rules (follow exactly):\n"
    "  - Format: ^[SOURCE:START-END]\n"
    "  - SOURCE must be the exact source filename given below — copy it character-for-character. "
    "Do NOT write the word 'FILENAME', 'SOURCE', or any other placeholder; use only the actual filename.\n"
    "  - START-END is the 1-based line range in the numbered source text (use a hyphen, never a comma).\n"
    "  - Example: if the source filename is '{filename}' and the claim is on lines 7-9, write "
    "^[{filename}:7-9]\n\n"
    "Do not annotate headings, transition sentences, or [[wikilinks]].\n"
    "IMPORTANT: The source has exactly {total_lines} lines. "
    "Never write a line number greater than {total_lines}. "
    "If the relevant content is not visible in the excerpt, skip the citation for that paragraph.\n"
    "Return ONLY the annotated section — identical to the input except for added ^[...] markers.\n\n"
    "Source filename: {filename}\n\n"
    "Source text ({total_lines} lines, numbered):\n{numbered_source}\n\n"
    "Page section to annotate:\n{section}"
)

_CONFIDENCE_RANK = {"high": 3, "medium": 2, "low": 1}


def _backfill_okf_fields(page: "WikiPage", analysis: dict, source: str) -> None:
    """Backfill type and resource on pages that predate v0.9.0. Never overwrites existing values.

    Uses getattr so this is safe against pages loaded from stale bytecode or any
    other path where WikiPage was instantiated before the type/resource fields existed.
    """
    if getattr(page, "type", None) is None:
        page.type = analysis.get("type") or None
    if getattr(page, "resource", None) is None and is_url(source):
        page.resource = source


def _confidence_passes_threshold(confidence: str, min_confidence: str) -> bool:
    return _CONFIDENCE_RANK.get(confidence, 0) >= _CONFIDENCE_RANK.get(min_confidence, 0)


_SLUG_BLACKLIST = frozenset({
    "wikilinks", "wikilink", "wiki", "obsidian", "dataview",
    # URL path segments that are never meaningful topic names
    "watch", "embed", "video", "index", "page", "post", "article", "content",
})

# Matches any YouTube URL form and captures the 11-char video ID.
_YOUTUBE_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?v=|shorts/|live/|embed/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def _canonical_source(source: str) -> str:
    """Normalise YouTube URL variants to a single canonical form.

    youtu.be/<id>, /shorts/, /live/, /embed/ all become
    https://www.youtube.com/watch?v=<id> so dedup hashes are consistent.
    """
    m = _YOUTUBE_ID_RE.search(source)
    if m:
        return f"https://www.youtube.com/watch?v={m.group(1)}"
    return source


def _coerce_str_list(lst: object) -> list[str]:
    """Ensure every item in an LLM-returned list is a plain string.

    Some models return entities as dicts ({"name": "Canada", "type": "location"})
    instead of strings.  Extract the most useful field or fall back to str().
    """
    if not isinstance(lst, list):
        return []
    result = []
    for item in lst:
        if isinstance(item, str):
            result.append(item)
        elif isinstance(item, dict):
            value = item.get("name") or item.get("value") or item.get("label") or item.get("text") or ""
            if value:
                result.append(str(value))
        else:
            result.append(str(item))
    return [s for s in result if s.strip()]


def _parse_json_response(text: str) -> dict:
    """Parse a JSON object from an LLM response, handling markdown code fences."""
    text = text.strip()
    # Direct parse
    try:
        result = json.loads(text)
        if isinstance(result, dict):
            return result
        # LLM sometimes wraps the dict in a top-level array; unwrap first element
        if isinstance(result, list) and result and isinstance(result[0], dict):
            return result[0]
    except json.JSONDecodeError:
        pass
    # Strip markdown code block: ```json ... ``` or ``` ... ```
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    # Find first {...} in the response
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return {}


def _slugify(title: str) -> str:
    # Decompose accented characters (é → e + combining accent) so they map to ASCII
    normalized = unicodedata.normalize("NFKD", title)
    # Keep ASCII alphanumeric and CJK character blocks (valid Obsidian filename chars)
    slug = re.sub(
        r"[^a-z0-9\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]+",
        "-",
        normalized.lower(),
    ).strip("-")
    # Fallback: if title was entirely symbols with no slug-able chars, use a content hash.
    # Non-security use (filename collision avoidance only) — md5 is fine here.
    return slug or "page-" + hashlib.md5(title.encode()).hexdigest()[:8]  # security-scan: allow


def _url_sidecar_name(url: str) -> str:
    """Derive a collision-resistant sidecar name from a URL.

    Uses the last two non-empty path segments joined with '-' so that URLs
    sharing the same terminal segment (e.g. /profile/dennis-ritchie vs
    /biography/dennis-ritchie) get distinct sidecar files and citation names.
    Single-segment paths fall back to that segment alone.
    """
    bare = url.split("?")[0].rstrip("/")
    parts = [seg for seg in bare.split("/") if seg]
    # parts[0] = "https:", parts[1] = domain — skip both
    segments = parts[2:] if len(parts) > 2 else parts[1:] if len(parts) > 1 else parts
    if len(segments) >= 2:
        name = f"{segments[-2]}-{segments[-1]}"
    elif segments:
        name = segments[-1]
    else:
        name = "url-source"
    return re.sub(r"[^A-Za-z0-9.\-]", "-", name).strip("-")[:80] or "url-source"


def _strip_leading_frontmatter(content: str) -> str:
    """Remove a leading YAML frontmatter block from LLM-generated page content.

    Some models return page_content as a full Obsidian markdown file including
    a ---...--- block.  write_page() adds its own block, producing double-frontmatter
    that corrupts BM25 indexing (YAML syntax becomes the searchable body text).
    """
    content = content.strip()
    split = split_frontmatter(content)
    if split is not None:
        return split[1].lstrip("\n")
    return content


def _files_match(a: str, b: str) -> bool:
    """Return True if two source paths refer to the same file (handles abs vs relative).

    Uses Path.parts comparison so 'notes.pdf' doesn't falsely match
    'other/notes.pdf' and 'raw_sources/notes.pdf' are treated as distinct.
    """
    if a == b:
        return True
    pa, pb = Path(a), Path(b)
    abs_a, abs_b = pa.is_absolute(), pb.is_absolute()
    if abs_a and not abs_b:
        pa_parts, pb_parts = pa.parts, pb.parts
        return pa_parts[-len(pb_parts):] == pb_parts if pb_parts else False
    if abs_b and not abs_a:
        pa_parts, pb_parts = pa.parts, pb.parts
        return pb_parts[-len(pa_parts):] == pa_parts if pa_parts else False
    if not abs_a and not abs_b:
        # Legacy pages stored "notes.pdf"; current ones store "raw_sources/notes.pdf".
        def _bare(parts: tuple) -> tuple:
            return parts[1:] if len(parts) > 1 and parts[0] == "raw_sources" else parts
        return _bare(pa.parts) == _bare(pb.parts)
    return False


def _source_in_page(page: "WikiPage", source: str) -> bool:
    """Return True if *source* is already recorded in page.sources."""
    return any(_files_match(s.file, source) for s in (page.sources or []))


def _local_source_exists(file: str, wiki_root: "Path | None") -> bool:
    """Return True when a local (non-URL) source file still exists on disk.

    Handles both absolute stored paths and legacy relative paths (resolved
    against ``wiki_root/raw_sources/`` then ``wiki_root/``).
    """
    p = Path(file)
    if p.is_absolute():
        return p.exists()
    if wiki_root:
        return (
            (wiki_root / "raw_sources" / file).exists()
            or (wiki_root / file).exists()
        )
    return p.exists()


def _reset_for_force_rebuild(page: "WikiPage") -> None:
    """Clear fields that must be regenerated when force-re-ingesting a contradicted page."""
    page.contradiction_note = None
    page.unresolved_note = None
    page.content = ""
    page.sources = []


def _purge_dead_sources(page: "WikiPage", wiki_root: "Path | None") -> None:
    """Remove local-file source refs whose files no longer exist on disk.

    Called during force re-ingest so that the subsequent lint run does not
    immediately re-stale the page because of deleted temp or moved files.
    """
    if not page.sources:
        return
    page.sources = [
        s for s in page.sources
        if not s.file or is_url(s.file) or _local_source_exists(s.file, wiki_root)
    ]


def _append_source_ref(page: "WikiPage", ref: "SourceRef") -> None:
    """Append or update ref in page.sources, deduplicating on file path alone.

    When the same file is re-ingested (e.g. the session grew and the hash changed),
    the existing entry is updated in place rather than appended as a second entry.
    Also handles abs-vs-relative path variants for the same underlying file.
    """
    # Deduplicate existing sources by file path (keep first, discard later duplicates)
    seen_files: set[str] = set()
    clean: list["SourceRef"] = []
    for s in page.sources:
        if s.file not in seen_files:
            seen_files.add(s.file)
            clean.append(s)
    page.sources = clean

    # Update in place if the file (in any abs/rel form) is already present
    for s in page.sources:
        if _files_match(s.file, ref.file):
            s.file = ref.file  # upgrades a legacy absolute path to the portable form
            s.hash = ref.hash
            s.size = ref.size
            s.ingested = ref.ingested
            s.truncated = ref.truncated
            return

    page.sources.append(ref)


def _strip_sections_from_source(content: str, source_stem: str) -> str:
    """Remove top-level sections that are attributed to *source_stem* via citation markers.

    A section is considered attributed to *source_stem* when its body (up to the next
    same-or-higher-level heading) contains at least one ``^[source_stem:N-M]`` citation.
    Sections with no citations are left in place — they are LLM-written intro text that
    cannot be attributed to any single source.

    Called during force re-ingest of a source already present in a multi-source page so
    the old contribution is replaced rather than accumulated alongside the new one.
    """
    pat = re.compile(r"\^\[" + re.escape(source_stem) + r":\d+-\d+\]", re.IGNORECASE)
    lines = content.split("\n")
    spans = _section_spans(_strip_code_blocks(content).split("\n"))
    if not spans:
        return content

    remove: set[int] = set()
    for span in spans:
        body_lines = lines[span.start + 1:span.end]
        if pat.search("\n".join(body_lines)):
            remove.update(range(span.start, span.end))

    if not remove:
        return content
    return "\n".join(l for i, l in enumerate(lines) if i not in remove).strip()


def _merge_section_into_page(
    page: "WikiPage",
    section: str,
    source: str,
    src_hash: str,
    source_len: int,
    truncated: bool,
) -> None:
    """Add *section* to *page* and record the source reference, never losing text.

    When *source* is re-ingested, its old contribution is replaced by the new
    section, so a changed source does not leave old and new versions side by
    side: the whole body when it is the page's only source, or the sections that
    cite it (:func:`_strip_sections_from_source`) when the page has others too.
    That replacement is kept only if it drops no sentence of the page. The update
    step writes only what the page does not already cover, so replacing blindly
    discarded everything else: a demo batch ingest cut alan-turing.md from 55 KB
    to 2 KB. Otherwise, and for a new source, the section is appended and any
    heading it repeats is folded into the existing one
    (:func:`merge_duplicate_sections`, which keeps every sentence and drops
    paragraphs repeated word for word). If even that would lose a sentence, the
    section is appended without merging.
    """
    before = page.content or ""
    name = Path(source).name
    if before.strip() and any(_files_match(s.file, source) for s in (page.sources or [])):
        others = [s for s in page.sources if not _files_match(s.file, source)]
        stripped = _strip_sections_from_source(before, name) if others else ""
        replaced = f"{stripped.rstrip()}\n\n{section}" if stripped.strip() else section
        if not dropped_sentences(before, replaced):
            page.content = replaced
            _append_source_ref(page, SourceRef(file=source, hash=src_hash, size=source_len,
                                               ingested=date.today().isoformat(), truncated=truncated))
            return
        # The usual case: the update adds new material rather than restating the page.
        logger.info("ingest: kept the existing text and added the new section from %s", name)
    combined = f"{before.rstrip()}\n\n{section}" if before.strip() else section
    merged = merge_duplicate_sections(combined).content
    if before.strip() and dropped_sentences(before, merged):
        logger.warning("ingest: merging %s into the page would drop text; appending without merging", name)
        merged = combined
    page.content = merged
    _append_source_ref(page, SourceRef(
        file=source,
        hash=src_hash,
        size=source_len,
        ingested=date.today().isoformat(),
        truncated=truncated,
    ))


def _propagate_source_update(
    store: "WikiStorage", source_url: str, new_truncated: bool, new_size: int, skip_slug: str
) -> None:
    """After a force reingest, sync truncated/size on every OTHER page that still references source_url.

    When the LLM chooses action=create for a re-ingested URL, the source moves to a new page
    while the old page keeps a stale SourceRef(truncated=True).  This walks all other pages
    and updates the flag so lint stops reporting a warning that the user already resolved.
    """
    for slug in store.all_slugs():
        if slug == skip_slug:
            continue
        page = store.read_page(slug)
        if not page:
            continue
        changed = False
        for ref in (page.sources or []):
            if ref.file == source_url and (ref.truncated != new_truncated or ref.size != new_size):
                ref.truncated = new_truncated
                ref.size = new_size
                changed = True
        if changed:
            with store.page_lock(slug):
                store.write_page(slug, page)
            logger.debug("ingest: propagated truncation update to slug=%s source=%s", slug, source_url[:80])


_FALLBACK_BODY_CHARS = 4000  # source characters kept when the LLM wrote no page body


def _fallback_body(title: str, text: str, source_name: str, source_len: int) -> str:
    """Page body built from the raw source when the LLM returned no ``page_content``.

    Keeps the first ``_FALLBACK_BODY_CHARS`` characters. When the source is longer the cut
    is logged and marked on the page, so a thin page is not mistaken for a complete one.
    """
    body = f"# {title}\n\n{text[:_FALLBACK_BODY_CHARS]}"
    if source_len > _FALLBACK_BODY_CHARS:
        logger.warning(
            "ingest: no page_content from the LLM for %s; page body truncated to the first "
            "%d of %d source characters",
            source_name, _FALLBACK_BODY_CHARS, source_len,
        )
        body += (
            f"\n\n> Truncated: showing the first {_FALLBACK_BODY_CHARS:,} of {source_len:,} "
            f"characters of {source_name}. Re-ingest with `--force` to retry."
        )
    return body


def _rebuilt_body(page_content: str, title: str, text: str, source_name: str, source_len: int) -> str:
    """Full page body for a force re-ingest of a contradicted page: the LLM-generated
    page_content when there is one, else the title and the start of the source."""
    if page_content.strip():
        return _strip_leading_frontmatter(page_content)
    return _fallback_body(title, text, source_name, source_len)


def _extract_key_data(source_text: str) -> list[str]:
    """Extract numerical facts, formulas, and rates from source text deterministically.

    Returns a deduplicated list of strings. Multi-line code blocks are kept as a
    single item (with embedded newlines) so _format_key_section can wrap them in
    fenced code blocks rather than emitting individual disconnected bullet lines.
    """
    items: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        item = item.strip()
        if item and item not in seen:
            seen.add(item)
            items.append(item)

    for m in _CODE_BLOCK_RE.finditer(source_text):
        content = m.group(1).strip()
        if not content:
            continue
        lines = [l.strip() for l in content.splitlines() if l.strip()]
        if len(lines) == 1:
            _add(lines[0])
        else:
            # Keep the whole block so it renders as fenced code, not disconnected bullets
            _add(content)

    for m in _BOLD_BULLET_NUM_RE.finditer(source_text):
        _add(f"{m.group(1).strip()} — {m.group(2).strip()}")

    for m in _FORMULA_LINE_RE.finditer(source_text):
        candidate = m.group(0).strip()
        # Skip lines already found in a code block (avoid duplicates)
        if candidate not in seen:
            _add(candidate)

    return items


def _format_key_section(items: list[str]) -> str:
    """Format key data items as a Markdown section.

    Single-line items become bullet list entries; multi-line items (from code
    blocks) are wrapped in fenced code blocks so they render correctly.
    """
    parts: list[str] = []
    for item in items:
        if "\n" in item:
            parts.append(f"```\n{item}\n```")
        else:
            parts.append(f"- {item}")
    return "\n\n## Key Data\n\n" + "\n\n".join(parts)


class IngestAgent(BaseAgent):
    def __init__(self, provider: LLMProvider, store: WikiStorage, search: HybridSearch,
                 log_writer: LogWriter, audit_db: AuditDB, cache: CacheManager,
                 max_pages: int = 15, wiki_root: Optional[Path] = None,
                 cache_version: str = DECISION_CACHE_VERSION,
                 fetch_timeout: int = 30,
                 routing_path: Optional[Path] = None,
                 cfg=None,
                 allow_external_paths: bool = False,
                 url_policy: Optional[UrlPolicy] = None) -> None:
        super().__init__(provider, cfg)
        self._store = store
        self._search = search
        self._log = log_writer
        self._audit = audit_db
        self._cache = cache
        self._max_pages = max_pages
        self._wiki_root = Path(wiki_root) if wiki_root is not None else None
        self._routing_path = Path(routing_path) if routing_path is not None else None
        self._allow_external_paths = allow_external_paths
        self._cache_version = cache_version
        self._skill_agent = SkillAgent(skill_kwargs={
            "url": {"fetch_timeout": fetch_timeout,
                    "fetcher": make_fetcher(url_policy or url_policy_from_config(cfg))},
            "youtube": {"provider": self._provider},
            "image": {"provider": self._provider},
        })
        self._purpose = self._load_purpose()

    def _claim_url_name(self, name: str, url: str) -> str:
        """*name*, or a distinct one when another source already uses it."""
        if not self._wiki_root:
            return name
        from synthadoc.agents.lint_agent import _citation_source_names
        stem = Path(name).stem
        taken = any(
            s.file != url and stem in {Path(n).stem for n in _citation_source_names(s.file)}
            for slug in self._store.list_pages()
            if (page := self._store.read_page(slug))
            for s in (page.sources or []))
        return claim_name(self._wiki_root / ".synthadoc" / "extracted", name, url,
                          taken_by_another=taken)

    def _write_sidecar(self, source_path: str, text: str, pagemap: dict) -> None:
        """Write .synthadoc/extracted/<name>.txt and (for PDFs) <name>.pdf.pagemap."""
        if not self._wiki_root:
            return
        extracted_dir = self._wiki_root / ".synthadoc" / "extracted"
        extracted_dir.mkdir(parents=True, exist_ok=True)
        name = Path(source_path).stem
        (extracted_dir / f"{name}.txt").write_text(text, encoding="utf-8", newline="\n")
        if pagemap:
            (extracted_dir / f"{name}.pdf.pagemap").write_text(
                json.dumps(pagemap, indent=2), encoding="utf-8", newline="\n"
            )

    async def _annotate_citations(
        self, section: str, source_text: str, filename: str, bust_cache: bool = False
    ) -> tuple[str, list[dict]]:
        """Pass 4: annotate section with ^[filename:L-L] markers.

        Returns (annotated_section, citation_list). On any failure returns
        (original_section, []) so ingest always succeeds.
        """
        if not section.strip() or not source_text.strip():
            if not source_text.strip():
                logger.warning(
                    "Pass 4 skipped for %s — source text is empty; no citations added",
                    filename,
                )
                await self._audit.write_event(
                    "citation_pass4_skipped",
                    metadata={"source": filename, "error": "empty_source_text"},
                )
            return section, []

        # Bug C fix: truncate numbered source by line count, not character count.
        # Limit is configurable via [ingest] citation_source_lines in config.toml.
        _line_limit = int(getattr(getattr(self._cfg, "ingest", None), "citation_source_lines", _MAX_CITATION_LINES))
        source_lines = source_text.splitlines()
        total_lines = min(len(source_lines), _line_limit)
        numbered = "\n".join(
            f"{i+1}: {line}"
            for i, line in enumerate(source_lines[:_line_limit])
        )
        body_hash = hashlib.sha256(section.encode()).hexdigest()
        ck = make_cache_key(
            "citation-pass4",
            {"body_hash": body_hash, "filename": filename},
            version=CITATION_PASS4_CACHE_VERSION,
        )
        # Bug E fix: honour bust_cache flag
        cached = None if bust_cache else await self._cache.get(ck)
        if cached:
            annotated = cached
        else:
            try:
                _max_tok = int(getattr(getattr(self._cfg, "ingest", None), "citation_max_tokens", _CITATION_MAX_TOKENS))
                resp = await self._provider.complete(
                    messages=[Message(
                        role="user",
                        content=_CITATION_PROMPT.format(
                            filename=filename,
                            numbered_source=numbered,
                            section=section,
                            total_lines=total_lines,
                        ),
                    )],
                    temperature=0.0,
                    max_tokens=_max_tok,
                )
                raw = resp.text.strip() or section
                # Bug A fix: length-based sanity check replaces exact first-line match.
                # A response shorter than 80% of the section is likely structural garbage.
                if len(raw) < len(section) * _MAX_CITE_LEN_RATIO:
                    logger.warning(
                        "Pass 4 response for %s too short (%d vs %d chars) — using original section",
                        filename, len(raw), len(section),
                    )
                    await self._audit.write_event(
                        "citation_pass4_skipped",
                        metadata={"source": filename, "error": "response_too_short"},
                    )
                    return section, []
                # Structural check: if the response starts with JSON it is not a valid annotation.
                if raw.lstrip().startswith(('{', '[')):
                    logger.warning(
                        "Pass 4 response for %s looks like structured data — using original section",
                        filename,
                    )
                    await self._audit.write_event(
                        "citation_pass4_skipped",
                        metadata={"source": filename, "error": "response_not_markdown"},
                    )
                    return section, []
                # Secondary check: a key word from the section must appear in the response.
                _key_words = [w for w in section.replace("#", "").split() if len(w) >= 4]
                _key_word = _key_words[0].lower() if _key_words else ""
                if _key_word and _key_word not in raw.lower():
                    logger.warning(
                        "Pass 4 response for %s failed key-word check — using original section",
                        filename,
                    )
                    await self._audit.write_event(
                        "citation_pass4_skipped",
                        metadata={"source": filename, "error": "key_word_mismatch"},
                    )
                    return section, []
                annotated = raw
            except Exception as exc:
                logger.warning("Pass 4 citation annotation failed for %s: %s", filename, exc)
                await self._audit.write_event(
                    "citation_pass4_skipped",
                    metadata={"source": filename, "error": type(exc).__name__},
                )
                return section, []

        # Normalize single-line and multi-range citations to canonical N-N format
        # before extraction so they are not silently dropped or flagged as malformed.
        annotated = _normalize_citation_markers(annotated)

        # Safety clamp: remove citations whose start exceeds the source; clamp end
        # to total_lines so the LLM cannot produce out_of_range markers even when
        # it extrapolates chunk boundaries beyond the actual source length.
        def _clamp(m: re.Match) -> str:
            fname, start, end = m.group(1), int(m.group(2)), int(m.group(3))
            if start > total_lines:
                return ""
            if end > total_lines:
                end = total_lines
            return f"^[{fname}:{start}-{end}]"
        annotated = _CITATION_RE.sub(_clamp, annotated)

        # Bug B fix: case-insensitive filename comparison
        citations = [
            {
                "source_file": filename,
                "line_start": int(m.group(2)),
                "line_end": int(m.group(3)),
                "claim_excerpt": section.split("\n")[0][:_CITATION_EXCERPT_LEN],
            }
            for m in _CITATION_RE.finditer(annotated)
            if m.group(1).lower() == filename.lower()
        ]
        # Bug F fix: only cache when citations were actually produced
        if citations:
            await self._cache.set(ck, annotated)
        else:
            logger.warning(
                "Pass 4 produced no ^[filename:L-L] citations for %s — the configured model "
                "may not reliably follow the citation format. Consider switching to a more "
                "capable model (e.g. gemini-2.5-flash, minimax-m3, claude-haiku-4-5) for "
                "reliable citation annotation.",
                filename,
            )
            await self._audit.write_event(
                "citation_pass4_no_markers",
                metadata={"source": filename},
            )
        return annotated, citations

    async def _pick_routing_branch(self, slug: str, page: WikiPage, ri) -> str:
        """Ask LLM to select the best ROUTING.md branch for a newly created page."""
        from synthadoc.agents._routing import pick_routing_branches
        context = f"New page slug: {slug}\nTitle: {page.title}\nTags: {', '.join(page.tags)}"
        result = await pick_routing_branches(
            self._provider, ri.branches, context, multi=False
        )
        return result[0] if result else next(iter(ri.branches))

    async def _promote_stale_source_to_draft(self, source: str) -> None:
        """Find the stale page backed by *source* and promote it to DRAFT.

        Called when ``force=True`` on any ingest path so that the agentic
        re-ingest workflow does not leave known-stale pages in STALE state when
        the LLM chose to update or create a *different* page, or when the source
        content has not changed since the last ingest (``action=skip``).
        Idempotent: only promotes pages still in STALE state.
        """
        _p_resolved = Path(source).resolve()
        _wiki = self._wiki_root

        def _resolve_source_file(file: str) -> Path:
            """Resolve a stored source file path to absolute, mirroring _local_source_exists."""
            _sp = Path(file)
            if _sp.is_absolute():
                return _sp.resolve()
            if _wiki is not None:
                _cand = _wiki / "raw_sources" / file
                if _cand.exists():
                    return _cand.resolve()
                _cand = _wiki / file
                if _cand.exists():
                    return _cand.resolve()
            return _sp.resolve()

        for _slug in self._store.list_pages():
            _pg = self._store.read_page(_slug)
            _backed_by_source = _pg and _pg.sources and any(
                _resolve_source_file(s.file) == _p_resolved for s in _pg.sources
            )
            if _pg and _pg.status == LifecycleState.STALE and _backed_by_source:
                with self._store.page_lock(_slug):
                    _pg = self._store.read_page(_slug)
                    if _pg and _pg.status == LifecycleState.STALE:
                        _pg.status = LifecycleState.DRAFT
                        _purge_dead_sources(_pg, self._wiki_root)
                        self._store.write_page(_slug, _pg)
                        self._search.invalidate_index()
                if self._audit:
                    await self._audit.set_page_state(_slug, LifecycleState.DRAFT, TriggerSource.INGEST)
                    await self._audit.record_lifecycle_event(
                        _slug, LifecycleState.STALE, LifecycleState.DRAFT,
                        "re-ingest of stale page (skipped: content unchanged)",
                        TriggerSource.INGEST,
                    )
                logger.info("ingest skip+force: promoted stale page slug=%s to draft", _slug)
                break

    async def _analyse(self, text: str, bust_cache: bool = False) -> dict:
        """Step 1 — analysis pass: entity extraction + summary + OKF type. Cached by content hash."""
        text_hash = hashlib.sha256(text.encode()).hexdigest()
        ck = make_cache_key("analyse-v1", {"text_hash": text_hash}, version=ANALYSIS_CACHE_VERSION)
        if not bust_cache:
            cached = await self._cache.get(ck)
            if cached:
                return cached
        resp = await self._provider.complete(
            messages=[Message(role="user", content=f"{_ANALYSIS_PROMPT}{text[:3000]}")],
            temperature=0.0,
        )
        data = _parse_json_response(resp.text)
        if not isinstance(data, dict):
            data = {}
        data["entities"] = _coerce_str_list(data.get("entities", []))
        data["tags"] = _coerce_str_list(data.get("tags", []))
        data.setdefault("summary", text[:200])
        data.setdefault("relevant", True)
        data["_tokens"] = resp.total_tokens
        await self._cache.set(ck, data)
        return data

    async def _update_overview(self) -> None:
        """Regenerate wiki/overview.md from the 10 most-recently-modified pages."""
        if self._wiki_root is None:
            return
        await _regenerate_overview(self._wiki_root / "wiki", self._provider)

    def _stamp_content_hash(self, page: "WikiPage", source: str) -> None:
        if getattr(self, "_content_hash", ""):
            for ref in page.sources or []:
                if ref.file == source:
                    ref.content_hash = self._content_hash

    def _staging_policy(self) -> str:
        if getattr(self, "_force_staging", False):
            return "all"
        return self._cfg.ingest.staging_policy if self._cfg else "off"

    async def _snapshot_before_update(self, slug: str, state: str, content: str, source_name: str) -> None:
        """Keep a page's text from before an ingest update, so the update can be
        rolled back with the snapshot tools. Best effort: never fails the ingest."""
        if not content.strip():
            return
        try:
            await self._audit.record_lifecycle_event(
                slug, state, state, f"before ingest update from {source_name}",
                TriggerSource.INGEST, content_snapshot=content)
        except Exception:  # noqa: BLE001
            logger.warning("ingest: could not snapshot %s before updating it", slug, exc_info=True)

    def _candidate_store(self) -> "WikiStorage | None":
        """Storage for the pages waiting for review, or None without a wiki root."""
        if self._wiki_root is None:
            return None
        from synthadoc.storage.wiki import WikiStorage as _WS
        return _WS(self._wiki_root / "wiki" / "candidates")

    def _has_candidate(self, slug: str) -> bool:
        cands = self._candidate_store()
        return cands is not None and cands.page_exists(slug)

    async def _update_existing_page(
        self, slug: str, *, force: bool, analysis: dict, source: str, p: Path, text: str,
        extracted, policy: str, bust_cache: bool, src_hash: str, source_len: int,
        truncated: bool, build_section, into_candidate: bool = False,
    ) -> "tuple[bool, list[dict] | None]":
        """Merge an ingest into an existing page. Returns (staged, citations).

        ``into_candidate`` merges into the page already waiting for review under this slug
        and writes it back there, so a second source staged under one slug adds to the first
        instead of replacing it.

        ``citations`` is None when the page no longer exists. The citation pass is an
        LLM call and the snapshot is an audit write; both await, so neither may run
        under the page lock (a thread lock held across an await blocks the event loop
        when another task asks for the same slug). The section is built and annotated
        first from a lock-free read, then the lock is taken for the read, merge and
        write only. If the page's state changed while annotating, so that the
        full-rebuild decision differs, the section is rebuilt for the new state.
        """
        base = self._candidate_store() if into_candidate else self._store
        for _attempt in range(3):
            peek = base.read_page(slug)
            if peek is None:
                return False, None
            rebuild = force and peek.status == LifecycleState.CONTRADICTED
            section = build_section(rebuild)
            # Pass 0: append Key Data section for deterministic numerical preservation
            key_items = _extract_key_data(text)
            if len(key_items) >= _KEY_DATA_MIN_ITEMS:
                section = section + _format_key_section(key_items)
            # Pass 4: annotate only the new section
            section, citations = await self._annotate_citations(
                section, extracted.text, p.name, bust_cache=bust_cache)

            with self._store.page_lock(slug):
                page = base.read_page(slug)
                if page is None:
                    return False, None
                if (force and page.status == LifecycleState.CONTRADICTED) != rebuild:
                    continue
                before_state, before_content = page.status, page.content or ""
                # Reset stale pages to draft on re-ingest
                if page.status == LifecycleState.STALE:
                    page.status = LifecycleState.DRAFT
                    self._stale_to_draft_slug = slug
                # Force re-ingest of a contradicted page: fully regenerate the page body
                # from the source rather than appending sections. Appending corrupts it
                # because _merge_section_into_page falls back to an append when the
                # dropped-sentences check fails (contradiction notes were added after the
                # original ingest). Do NOT change the lifecycle state here: the caller
                # (contradiction resolver) owns the contradicted->active transition via
                # tool_transition_lifecycle_state after re-lint.
                if rebuild:
                    _reset_for_force_rebuild(page)
                if force:
                    _purge_dead_sources(page, self._wiki_root)
                _backfill_okf_fields(page, analysis, source)
                page.updated = date.today().isoformat()
                # Scrub stale out-of-range citations from previous reingests
                page.content = _scrub_source_citations(page.content, p.name, extracted.text)
                _merge_section_into_page(page, section, portable_source_path(source, self._wiki_root),
                                         src_hash or "", source_len, truncated)
                self._stamp_content_hash(page, source)
                if into_candidate:
                    base.write_page(slug, page)
                    staged = True
                else:
                    staged = self._write_or_stage(slug, page, policy)
            if not staged:
                await self._snapshot_before_update(slug, before_state, before_content, p.name)
            return staged, citations
        raise RuntimeError(f"page {slug} kept changing state during ingest; retry the job")

    def _write_or_stage(self, slug: str, page: "WikiPage", policy: str) -> bool:
        """Write page directly to wiki/ or to candidates/ when policy requires it.
        Returns True if staged, False if written directly."""
        if policy == "all" and self._wiki_root:
            from synthadoc.storage.wiki import WikiStorage as _WS
            cand_dir = self._wiki_root / "wiki" / "candidates"
            cand_dir.mkdir(exist_ok=True)
            _WS(cand_dir).write_page(slug, page)
            return True
        from dataclasses import asdict as _asdict
        from synthadoc.agents.content_health_scanner import scan_page as _scan_page
        try:
            thin_min = int(self._cfg.content_health.thin_section_min_words) if self._cfg else 50
        except (TypeError, AttributeError, ValueError):
            thin_min = 50
        page.content_health_issues = [_asdict(i) for i in _scan_page(slug, page.content, thin_min)]
        self._store.write_page(slug, page)
        self._search.invalidate_index()
        return False

    def _load_purpose(self) -> str:
        """Load wiki/purpose.md for scope filtering. Returns '' if absent."""
        if self._wiki_root is None:
            return ""
        p = self._wiki_root / "wiki" / "purpose.md"
        if not p.exists():
            return ""
        return p.read_text(encoding="utf-8")[:12000]

    def _hash(self, path: str) -> tuple[str, int]:
        data = Path(path).read_bytes()
        return hashlib.sha256(data).hexdigest(), len(data)

    def _needs_file_check(self, source: str) -> bool:
        """Return True when source must exist as a local file before ingestion."""
        return self._skill_agent.needs_path_resolution(source)

    async def _already_ingested(self, src_hash: str, src_size: int) -> bool:
        """Return True only if this source was ingested AND its wiki page still exists."""
        existing = await self._audit.find_by_hash(src_hash, src_size)
        if not existing:
            return False
        wiki_page = existing.get("wiki_page", "")
        return not wiki_page or self._store.page_exists(wiki_page)

    async def run(  # type: ignore[override]
        self, source: str, force: bool = False, bust_cache: bool = False,
        refresh: bool = False,
    ) -> IngestResult:
        """Public entry point.

        Errors are not suppressed: callers access result attributes directly,
        so a ``None`` fallback would replace one exception with an
        ``AttributeError``.  Let errors propagate.
        """
        return await self._run(source, force=force, bust_cache=bust_cache, refresh=refresh)

    def _safe_default(self) -> None:  # type: ignore[override]
        """Never reached — ``run()`` does not suppress errors."""
        return None

    async def _run(self, source: str, force: bool = False, bust_cache: bool = False,
                   refresh: bool = False) -> IngestResult:
        source = _canonical_source(source)
        self._content_hash = ""          # set below for URL sources
        self._force_staging = False      # a refresh never publishes
        result = IngestResult(source=source)

        if self._needs_file_check(source):
            p = Path(source).resolve()

            # Synthadoc's own state and secrets, wherever they are and whatever the settings.
            if is_protected_source(p, self._wiki_root):
                raise PermissionError(_PROTECTED_REFUSAL)

            # Security: reject sources outside wiki_root unless the operator has set
            # [server] allow_external_paths = true in config.toml (or the env var
            # SYNTHADOC_ALLOW_EXTERNAL_PATHS=1).  This flag must remain enabled for any
            # wiki that has pages originally ingested from external paths — lint and
            # resolver workflows re-ingest those pages from their recorded source_path.
            if self._wiki_root is not None and not self._allow_external_paths:
                root_resolved = self._wiki_root.resolve()
                try:
                    p.relative_to(root_resolved)
                except ValueError:
                    # Log the operator hint server-side only — the exception message
                    # is stored in the job record and visible to API clients, so it
                    # must not contain server-internal paths or config details.
                    logger.warning(
                        "External-path ingest blocked for %s (outside %s). "
                        "Set [server] allow_external_paths = true in "
                        ".synthadoc/config.toml to permit this.",
                        p, root_resolved,
                    )
                    raise PermissionError(
                        f"Source is outside the wiki root. "
                        f"External-path ingestion is disabled on this server."
                    )

            # Existence is checked only after the path is known to be allowed, so a caller
            # cannot tell which files exist outside the wiki by comparing the two errors.
            if not p.exists():
                raise FileNotFoundError(f"Source not found: {source}")
            if p.stat().st_size == 0:
                raise ValueError(f"Source file is empty: {source}")

            # Dedup: hash + size (file sources only)
            src_hash, src_size = self._hash(str(p))

            # Check for hash collision (same hash, different size)
            if not force:
                existing = await self._audit.find_by_hash_only(src_hash)
                if existing and existing["size"] != src_size:
                    logger.warning(
                        "Hash collision detected: hash=%s matches existing record but size differs "
                        "(existing=%d, current=%d). Treating as new source.",
                        src_hash, existing["size"], src_size
                    )
                elif await self._already_ingested(src_hash, src_size):
                    result.skipped = True
                    result.skip_reason = "already ingested"
                    return result

            # Normalise to absolute path so the skill always receives an OS path,
            # not whatever vault-relative or CWD-relative string the caller passed in.
            source = str(p)

        # For URL / non-file sources p, src_hash, src_size are not set above.
        # Provide safe defaults so the audit call at the end always succeeds.
        if not self._needs_file_check(source):
            p = Path(_url_sidecar_name(source))
            _canonical = _canonical_source(source)
            src_hash = hashlib.sha256(_canonical.encode()).hexdigest()
            src_size = len(_canonical.encode())
            if not force and not refresh and await self._already_ingested(src_hash, src_size):
                result.skipped = True
                result.skip_reason = "already ingested"
                return result

        # Web search decomposition: detect intent, decompose into keyword sub-queries,
        # fire N parallel Tavily searches, deduplicate URLs across results.
        try:
            _skill_meta = self._skill_agent.detect_skill(source)
            _is_web_search = _skill_meta.name == "web_search"
        except Exception:
            _is_web_search = False

        if _is_web_search:
            _bare_query = _WEB_INTENT_RE.sub("", source).strip() or source
            _sub_queries = await SearchDecomposeAgent(self._provider).run(_bare_query) or [_bare_query]
            _sub_results = await asyncio.gather(*[
                self._skill_agent.extract(f"search for: {q}") for q in _sub_queries
            ])
            _seen: set[str] = set()
            _merged_urls: list[str] = []
            for _r in _sub_results:
                for _url in _r.metadata.get("child_sources", []):
                    if _url not in _seen:
                        _seen.add(_url)
                        _merged_urls.append(_url)
            from synthadoc.skills.base import ExtractedContent as _EC
            extracted = _EC(
                text="", source_path=source,
                metadata={"child_sources": _merged_urls, "query": _bare_query,
                          "results_count": len(_merged_urls)},
            )
        else:
            _skill_timeout = (
                self._cfg.agents.llm_timeout_seconds
                if self._cfg and self._cfg.agents.llm_timeout_seconds > 0
                else None
            )
            if _skill_timeout:
                try:
                    extracted = await asyncio.wait_for(
                        self._skill_agent.extract(source), timeout=float(_skill_timeout)
                    )
                except asyncio.TimeoutError:
                    raise TimeoutError(
                        f"Skill extraction timed out after {_skill_timeout}s for source: {source}. "
                        f"Increase [agents] llm_timeout_seconds in .synthadoc/config.toml "
                        f"or skip image sources if your provider does not support vision."
                    )
            else:
                extracted = await self._skill_agent.extract(source)

        # Web search fan-out: return child sources; orchestrator enqueues them as jobs
        if extracted.metadata.get("child_sources"):
            result.child_sources = extracted.metadata["child_sources"]
            return result

        # If the skill returned a cleaner slug (e.g. YouTube's "youtube-{video_id}"),
        # use it as p so the sidecar and citation filename are meaningful and unique.
        # Without this, all YouTube URLs share the same sidecar name "watch" (from
        # the URL path segment "watch?v=…").
        if is_url(source) and not _is_web_search:
            _meta_slug = extracted.metadata.get("suggested_slug", "")
            if _meta_slug:
                p = Path(_slugify(_meta_slug))
        if is_url(source) and not _is_web_search and extracted.text:
            p = Path(self._claim_url_name(p.name, source))

        if is_url(source) and not _is_web_search and extracted.text:
            self._content_hash = content_digest(extracted.text)
        if refresh:
            # Before the text file is written: the live page cites the current one.
            if not extracted.text.strip():
                result.skipped = True
                result.skip_reason = "no extractable text"
                return result
            if await refresh_listing_pages(
                    self, source=source, name=p.name, text=extracted.text,
                    src_hash=src_hash, src_size=src_size, result=result):
                return result
            self._force_staging = True

        # Write text sidecar so the Obsidian Source Viewer can display extracted content.
        #   local file  → not is_url, not _is_web_search → sidecar from source path
        #   http/s URL  → is_url → sidecar keyed by URL slug (str(p))
        #   intent phrase ("search for: …") → _is_web_search=True → skip: the source string
        #     contains ":" which macOS treats as a path separator; content arrives via child_sources.
        #     (If Tavily returns no results the child_sources early-return was skipped, but we still
        #     must not attempt to write a sidecar with an intent phrase as the filename.)
        page_boundaries = extracted.metadata.get("page_boundaries", {})
        if not is_url(source) and not _is_web_search:
            self._write_sidecar(source, extracted.text, page_boundaries)
        elif is_url(source) and extracted.text:
            self._write_sidecar(str(p), extracted.text, page_boundaries)

        # Skill-level token costs (e.g. vision pre-pass in ImageSkill)
        if extracted.metadata.get("tokens_input"):
            result.tokens_used += extracted.metadata["tokens_input"] + extracted.metadata.get("tokens_output", 0)
            result.input_tokens += extracted.metadata["tokens_input"]
            result.output_tokens += extracted.metadata.get("tokens_output", 0)

        # Sanitize before any LLM call — strip injection vectors
        _clean_text, _san_warnings = _sanitize_source(extracted.text)
        if _san_warnings:
            logger.warning(
                "sanitizer stripped content from '%s': %s",
                source, ", ".join(_san_warnings),
            )
        extracted.text = _clean_text

        _max_chars = getattr(getattr(self._cfg, "ingest", None), "max_source_chars", 32000)
        _source_len = len(extracted.text)
        _truncated = _source_len > _max_chars
        text = extracted.text[:_max_chars]

        # Step 1: analysis pass (cached separately from decision)
        analysis = await self._analyse(text, bust_cache=bust_cache)
        result.tokens_used += analysis.pop("_tokens", 0)
        # input/output split not available for the analyse call (cached via _analyse)

        entities = _coerce_str_list(analysis.get("entities", []))
        tags = _coerce_str_list(analysis.get("tags", []))
        summary = analysis.get("summary", text[:1500])

        # Fallback: if LLM entity extraction returned nothing, extract key phrases
        # directly from the source text so BM25 always has meaningful search terms.
        if not entities:
            # English: capitalized noun phrases
            english = re.findall(r'\b[A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)*\b', text[:2000])
            # CJK: 2–6 consecutive chars — shorter is too granular, longer risks full sentences
            cjk = re.findall(
                r'[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]{2,6}',
                text[:2000],
            )
            entities = list(dict.fromkeys(english + cjk))[:12]
            logger.debug("Entity extraction returned empty; using text-extracted phrases: %s", entities)

        # Pass 2: hybrid search
        candidates = self._search.bm25_search(entities + tags, top_n=self._max_pages)

        # Build page context: top 5 candidates with content snippets
        pages_ctx = []
        for r in candidates[:5]:
            page = self._store.read_page(r.slug)
            if page:
                snippet = page.content[:600].replace("\n", " ")
                status_label = page.status if isinstance(page.status, str) else page.status.value
                headings = section_headings(page.content)[:_MAX_CONTEXT_HEADINGS]
                sections = f" | sections: {' ; '.join(headings)}" if headings else ""
                pages_ctx.append(f"[{r.slug}] status={status_label}{sections}: {snippet}")
        pages_str = "\n".join(pages_ctx) or "none"

        # Pass 3: decision (cached by text hash + candidate slugs + prompt hash)
        # prompt_hash is included so any change to purpose.md or the purpose_block
        # instructions automatically busts the cache.
        slugs = [r.slug for r in candidates]
        text_hash = hashlib.sha256(text.encode()).hexdigest()
        decision_prompt = _DECISION_PROMPT
        if self._purpose:
            purpose_block = (
                f"Wiki scope (from purpose.md):\n{self._purpose}\n\n"
                "action=\"skip\" means the source is completely OUTSIDE the wiki's domain "
                "(e.g. spam, medical receipts, unrelated e-commerce). "
                "action=\"skip\" must NEVER be used because a topic is already covered by an "
                "existing page — that is what action=\"update\" is for. "
                "A source that covers the same topic as an existing page should ALWAYS be "
                "action=\"update\" (to add its unique perspective, examples, or depth) or "
                "action=\"create\" (if it introduces a distinct sub-topic). "
                "IMPORTANT: never skip based on source format — a YouTube video, podcast "
                "transcript, or lecture by a researcher in this domain must be ingested.\n\n"
            )
            decision_prompt = purpose_block + _DECISION_PROMPT
        prompt_hash = hashlib.sha256(decision_prompt.encode()).hexdigest()[:16]
        ck2 = make_cache_key(
            "make-decision",
            {"text_hash": text_hash, "slugs": slugs, "prompt_hash": prompt_hash},
            version=self._cache_version,
        )
        cached2 = None if bust_cache else await self._cache.get(ck2)
        if cached2:
            result.cache_hits += 1
            decisions = cached2
        else:
            resp2 = await self._provider.complete(
                messages=[Message(role="user", content=decision_prompt.format(
                    pages=pages_str,
                    source_text=text,
                    entities=entities,
                ))],
                temperature=0.0,
            )
            result.tokens_used += resp2.total_tokens
            result.input_tokens += resp2.input_tokens
            result.output_tokens += resp2.output_tokens
            result.cache_read_tokens += resp2.cache_read_tokens
            result.cache_write_tokens += resp2.cache_write_tokens
            decisions = _parse_json_response(resp2.text)
            await self._cache.set(ck2, decisions)

        # Pass 4: writes based on action
        action = decisions.get("action", "create")

        # Sources with a structured summary (e.g. YouTube) always get their own
        # page so the executive summary and transcript are not appended to an
        # existing page.  Override update → create and let the LLM-supplied
        # new_slug stand; fall back to a slug derived from the source path.
        if extracted.metadata.get("has_summary") and action == "update":
            action = "create"
            if not decisions.get("new_slug"):
                decisions["new_slug"] = p.stem.lower().replace(" ", "-")
            logger.info(
                "ingest: has_summary source forced to create (was update) — slug=%s",
                decisions["new_slug"],
            )

        logger.info(
            "ingest decision: source=%s action=%s target=%s new_slug=%s | %s",
            source[:80], action,
            decisions.get("target", "") or "-",
            decisions.get("new_slug", "") or "-",
            (decisions.get("reasoning", "") or "")[:200],
        )

        if action == "skip":
            logger.warning(
                "ingest skip: source=%s — LLM deemed out of scope. reasoning=%s",
                source[:80], (decisions.get("reasoning", "") or "")[:300],
            )
            result.skipped = True
            result.skip_reason = "out of scope (purpose.md)"
            if force and self._needs_file_check(source):
                await self._promote_stale_source_to_draft(source)
            # Record the current hash so lint doesn't mark the page stale on the
            # next run just because the audit DB never saw this file version.
            await self._audit.record_ingest(src_hash, src_size, source,
                                            p.stem, result.tokens_used, result.cost_usd)
            return result
        target = decisions.get("target", "")
        new_slug = decisions.get("new_slug") or ""
        update_content = decisions.get("update_content", "")
        page_content = decisions.get("page_content", "")
        title = (
            extracted.metadata.get("title")
            or p.stem.replace("-", " ").replace("_", " ").title()
        )

        citations: list[dict] = []
        final_slug: str = ""
        _any_live_write = False  # True only when a page lands in wiki/ directly (not candidates)

        if action == "flag" and target and target not in LINT_SKIP_SLUGS and self._store.page_exists(target):
            flagged = None
            with self._store.page_lock(target):
                page = self._store.read_page(target)
                if page:
                    prev_status = page.status
                    page.status = LifecycleState.CONTRADICTED
                    page.unresolved_note = None  # clear any previous auto-resolve failure
                    reasoning = decisions.get("reasoning", "")
                    page.contradiction_note = (
                        f"Flagged while ingesting '{p.name}': {reasoning}" if reasoning
                        else f"Flagged while ingesting '{p.name}'"
                    )
                    self._store.write_page(target, page)
                    self._search.invalidate_index()
                    flagged = (prev_status, page.contradiction_note)
            # Audit writes await, so they run after the page lock is released: a lock
            # held across an await blocks the event loop when another task wants the slug.
            if flagged and self._audit:
                await self._audit.set_page_state(target, LifecycleState.CONTRADICTED, TriggerSource.INGEST)
                await self._audit.record_lifecycle_event(
                    target, flagged[0], LifecycleState.CONTRADICTED,
                    flagged[1], TriggerSource.INGEST,
                )
            result.pages_flagged.append(target)

        elif action == "update" and target and self._store.page_exists(target):
            if not text and not update_content:
                logger.warning(
                    "ingest: update skipped for slug=%s — no extractable content from %s",
                    target, source[:80]
                )
                result.skipped = True
                result.skip_reason = "no extractable text"
            else:
                # --force on an existing wiki page bypasses staging: the user is
                # explicitly updating a page they already own (e.g. clearing a
                # truncated-source flag). Routing to candidates/ would silently
                # leave the old page in wiki/ and confuse lint/report.
                policy = "off" if force else self._staging_policy()
                staged = False
                staged, _updated_citations = await self._update_existing_page(
                    target, force=force, analysis=analysis, source=source, p=p, text=text,
                    extracted=extracted, policy=policy, bust_cache=bust_cache,
                    # A page already waiting under this slug is what to extend; building on
                    # the live page again would replace what an earlier source added.
                    into_candidate=policy == "all" and self._has_candidate(target),
                    src_hash=src_hash, source_len=_source_len, truncated=_truncated,
                    build_section=lambda rebuild: (
                        extracted.text if extracted.metadata.get("has_summary")
                        else _rebuilt_body(page_content, title, text, p.name, _source_len) if rebuild
                        else update_content if update_content
                        else f"## From {p.name}\n\n{text[:1000]}"))
                if _updated_citations is not None:
                    citations = _updated_citations
                if staged:
                    logger.info("ingest: staged update to candidates slug=%s source=%s", target, source[:80])
                    result.pages_staged.append(target)
                else:
                    logger.info("ingest: updated page slug=%s source=%s", target, source[:80])
                    _any_live_write = True
                result.pages_updated.append(target)
                final_slug = target

        else:  # "create" or fallback
            # Don't create a page if there's no content to put in it
            if not text or not text.strip():
                logger.warning("Skipping page creation for %s — no text extracted", source)
                result.skip_reason = "no extractable text"
                result.skipped = True
            else:
                # Reject slugs that look like wiki syntax artifacts rather than real topics
                raw_slug = _slugify(new_slug or title)
                slug = raw_slug if raw_slug not in _SLUG_BLACKLIST else _slugify(title)
                # If title-based fallback is also blacklisted (e.g. URL path "watch"),
                # use the skill's suggested_slug or a hash-based ID rather than writing
                # a page with a generic, meaningless slug.
                if slug in _SLUG_BLACKLIST:
                    suggested = _slugify(extracted.metadata.get("suggested_slug", ""))
                    slug = suggested if suggested and suggested not in _SLUG_BLACKLIST \
                        else f"source-{src_hash[:12]}"

                if self._store.page_exists(slug) or self._has_candidate(slug):
                    # Slug already exists — never overwrite; append as update instead.
                    # A page waiting for review under this slug counts as existing: a second
                    # source for it is merged into the candidate, not written over it.
                    # --force bypasses staging for the same reason as the action=update
                    # branch above: the user is explicitly updating an existing page.
                    policy = "off" if force else self._staging_policy()
                    staged = False
                    staged, _updated_citations = await self._update_existing_page(
                        slug, force=force, analysis=analysis, source=source, p=p, text=text,
                        extracted=extracted, policy=policy, bust_cache=bust_cache,
                        into_candidate=self._has_candidate(slug) and (
                            not self._store.page_exists(slug) or policy == "all"),
                        src_hash=src_hash, source_len=_source_len, truncated=_truncated,
                        build_section=lambda rebuild: (
                            extracted.text if extracted.metadata.get("has_summary")
                            else _rebuilt_body(page_content, title, text, p.name, _source_len) if rebuild
                            else f"## From {p.name}\n\n{text[:1500]}"))
                    if _updated_citations is not None:
                        citations = _updated_citations
                    if staged:
                        logger.info("ingest: staged update to candidates slug=%s source=%s", slug, source[:80])
                        result.pages_staged.append(slug)
                    else:
                        logger.info("ingest: updated existing page slug=%s source=%s", slug, source[:80])
                        _any_live_write = True
                    result.pages_updated.append(slug)
                    final_slug = slug
                else:
                    if extracted.metadata.get("has_summary"):
                        body = extracted.text
                    elif page_content.strip():
                        body = _strip_leading_frontmatter(page_content)
                    else:
                        body = _fallback_body(title, text, p.name, _source_len)
                    # Pass 0: append Key Data section for deterministic numerical preservation
                    _key_items = _extract_key_data(text)
                    if len(_key_items) >= _KEY_DATA_MIN_ITEMS:
                        body = body + _format_key_section(_key_items)
                    # Pass 4: annotate the full new page body
                    body, citations = await self._annotate_citations(
                        body, extracted.text, p.name, bust_cache=bust_cache
                    )
                    # Prefer H1 from generated body over source-derived title
                    _h1 = re.search(r"^# (.+)", body, re.MULTILINE)
                    page_title = _h1.group(1).strip() if _h1 else title
                    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                    new_page = WikiPage(
                        title=page_title, tags=tags, # type: ignore
                        content=body,
                        status=LifecycleState.DRAFT, confidence="medium",
                        sources=[SourceRef(
                            file=portable_source_path(source, self._wiki_root),
                            hash=src_hash or "",
                            size=_source_len,
                            ingested=today,
                            truncated=_truncated,
                            content_hash=self._content_hash,
                        )],
                        created=today,
                        type=analysis.get("type") or None,
                        resource=source if is_url(source) else None,
                    )

                    # Staging fork: route to candidates/ based on policy
                    policy = self._staging_policy()
                    go_to_candidates = (policy == "all") or (
                        policy == "threshold"
                        and self._cfg is not None
                        and not _confidence_passes_threshold(
                            new_page.confidence,
                            self._cfg.ingest.staging_confidence_min,
                        )
                    )

                    if go_to_candidates and self._wiki_root:
                        from synthadoc.storage.wiki import WikiStorage as _WS
                        cand_dir = self._wiki_root / "wiki" / "candidates"
                        cand_dir.mkdir(exist_ok=True)
                        _WS(cand_dir).write_page(slug, new_page)
                        logger.info("ingest: staged to candidates slug=%s source=%s", slug, source[:80])
                        result.pages_staged.append(slug)
                        result.pages_created.append(slug)
                        final_slug = slug
                    else:
                        from dataclasses import asdict as _asdict
                        from synthadoc.agents.content_health_scanner import scan_page as _scan_page
                        try:
                            _thin_min = int(self._cfg.content_health.thin_section_min_words) if self._cfg else 50
                        except (TypeError, AttributeError, ValueError):
                            _thin_min = 50
                        new_page.content_health_issues = [
                            _asdict(i) for i in _scan_page(slug, new_page.content, _thin_min)
                        ]
                        with self._store.page_lock(slug):
                            self._store.write_page(slug, new_page)
                            self._search.invalidate_index()
                        logger.info("ingest: created page slug=%s source=%s", slug, source[:80])
                        result.pages_created.append(slug)
                        final_slug = slug
                        _any_live_write = True
                        self._store.append_to_index(slug, new_page.title)
                        if self._routing_path:
                            from synthadoc.core.routing import RoutingIndex
                            ri = RoutingIndex.parse(self._routing_path)
                            if ri.branches:
                                branch = await self._pick_routing_branch(slug, new_page, ri)
                                ri.add_slug(slug, branch)
                                ri.save(self._routing_path)

        # On force reingest, propagate updated truncated/size to any other page that
        # still holds a SourceRef for the same URL (e.g. the old page when the LLM
        # chose action=create for a source it previously appended to a different page).
        if bust_cache and final_slug and "://" in source:
            _propagate_source_update(self._store, source, _truncated, _source_len, final_slug)

        if (result.pages_created or result.pages_updated) and _any_live_write:
            await self._update_overview()

        self._log.log_ingest(source=p.name,
                             pages_created=result.pages_created,
                             pages_updated=result.pages_updated,
                             pages_flagged=result.pages_flagged,
                             tokens=result.tokens_used,
                             cost_usd=result.cost_usd,
                             cache_hits=result.cache_hits)
        _wiki_page = (result.pages_created + result.pages_updated
                      + result.pages_flagged or [title])[0]
        await asyncio.gather(
            self._audit.record_ingest(src_hash, src_size, source,
                                      _wiki_page, result.tokens_used, result.cost_usd),
            self._audit.record_claim_citations(final_slug or _wiki_page, citations)
            if citations else asyncio.sleep(0),
        )
        if self._audit:
            if result.pages_created:
                await self._audit.set_page_state(final_slug or _wiki_page, LifecycleState.DRAFT, TriggerSource.INGEST)
                await self._audit.record_lifecycle_event(
                    final_slug or _wiki_page, None, LifecycleState.DRAFT,
                    "new page created by ingest", TriggerSource.INGEST
                )
            elif result.pages_updated and getattr(self, "_stale_to_draft_slug", None):
                await self._audit.set_page_state(self._stale_to_draft_slug, LifecycleState.DRAFT, TriggerSource.INGEST)
                await self._audit.record_lifecycle_event(
                    self._stale_to_draft_slug, LifecycleState.STALE, LifecycleState.DRAFT,
                    "re-ingest of stale page", TriggerSource.INGEST
                )
        # Ensure the stale page that originally owned this source file is promoted
        # to draft even when the LLM chose to update or create a *different* page.
        # Idempotent — pages already in draft/active state are skipped.
        if force and self._needs_file_check(source):
            await self._promote_stale_source_to_draft(source)
        return result
