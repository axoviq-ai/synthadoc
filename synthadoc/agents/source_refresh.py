# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Refresh the pages built from a URL whose content changed (issue #680).

The result is always a candidate. A page with this as its only source is rebuilt from the new
content; a page with several is revised, so the other sources' text stays.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date

from synthadoc.agents.citations import CITATION_RE
from synthadoc.agents.content_health_fixes import dropped_sentences
from synthadoc.core import pending_sources
from synthadoc.core.sanitizer import sanitize
from synthadoc.providers.base import Message
from synthadoc.storage.wiki import LifecycleState, WikiStorage

_REBUILD = """You are refreshing a wiki page because its only source changed.
Write the whole page body in Markdown from the new source below, and nothing else.
Use only what the source says. Keep the page about: {title}

NEW SOURCE
{source}
"""

_REVISE = """You are refreshing a wiki page because one of its sources changed.
Return the whole page body in Markdown, and nothing else.
Change only what the changed source supports: replace its outdated statements, remove what it
no longer says, and add what is new. Keep every other statement and its ^[...] citation as it is.
Cite the changed source as ^[{name}:FIRST-LAST] using the line numbers below. Its previous
citations, ^[{name}:...], refer to old line numbers: renumber or remove them.

CURRENT PAGE: {title}
{page}

NEW SOURCE ({name})
{source}
"""


def content_digest(text: str) -> str:
    """Of the words, so re-wrapped or re-spaced text does not count as a change."""
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


_RELATED_SECTION = re.compile(r"^## Related\b.*?(?=^## |\Z)", re.MULTILINE | re.DOTALL)


def _keep_related(before: str, after: str) -> str:
    """Carry over "Related" sections: they are links to other pages, not claims from the source."""
    headings = {line.strip() for line in after.splitlines()}
    for match in _RELATED_SECTION.finditer(before):
        section = match.group(0).strip()
        if section.splitlines()[0].strip() not in headings:
            after = f"{after.rstrip()}\n\n{section}"
    return after


def _body(reply: str) -> str:
    text = reply.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    if text.startswith("---"):
        text = text.split("\n---", 1)[-1].strip()
    return text


async def _ask(agent, prompt: str, result) -> str:
    response = await agent._provider.complete(
        messages=[Message(role="user", content=prompt)], temperature=0.0, max_tokens=8192)
    result.input_tokens += response.input_tokens
    result.output_tokens += response.output_tokens
    result.tokens_used += response.input_tokens + response.output_tokens
    if response.truncated:
        raise ValueError("the model's reply was cut off at its length limit; nothing was staged")
    return _body(response.text)


async def refresh_listing_pages(agent, *, source: str, name: str, text: str, src_hash: str,
                                src_size: int, result) -> bool:
    """Stage a new version of every page that lists *source*. False when none does."""
    live = agent._store
    candidates = WikiStorage(agent._wiki_root / "wiki" / "candidates")
    targets = []
    for slug in sorted(set(live.list_pages()) | set(candidates.list_pages())):
        page = candidates.read_page(slug) or live.read_page(slug)
        ref = next((s for s in (page.sources or []) if s.file == source), None) if page else None
        if ref:
            targets.append((slug, page, ref))
    if not targets:
        return False

    digest = content_digest(text)
    open_pages = [t for t in targets if t[1].status != LifecycleState.ARCHIVED]
    changed = [t for t in open_pages if t[2].content_hash != digest]
    if not changed:
        result.skipped = True
        result.skip_reason = "unchanged" if open_pages else "the pages from this URL are archived"
        return True

    limit = getattr(getattr(agent._cfg, "ingest", None), "max_source_chars", 32000)
    clean, _ = sanitize(text)
    clean = clean[:limit]

    # Every page is written by the model before any is saved, so a failure stages nothing.
    rewritten = []
    for slug, page, ref in changed:
        if all(s.file == source for s in page.sources):
            body = await _ask(agent, _REBUILD.format(title=page.title, source=clean), result)
            citations = []
            if body:
                body, citations = await agent._annotate_citations(body, clean, name, bust_cache=True)
        else:
            numbered = "\n".join(f"{n}: {line}" for n, line in enumerate(clean.split("\n"), 1))
            body = await _ask(agent, _REVISE.format(
                title=page.title, page=page.content, name=name, source=numbered), result)
            citations = [
                {"source_file": name, "line_start": int(m.group(2)), "line_end": int(m.group(3)),
                 "claim_excerpt": page.title}
                for m in CITATION_RE.finditer(body) if m.group(1).lower() == name.lower()]
        if not body:
            raise ValueError(f"the model returned no text for page {slug}; nothing was staged")
        rewritten.append((slug, page, _keep_related(page.content or "", body), citations))

    (agent._wiki_root / "wiki" / "candidates").mkdir(exist_ok=True)
    for slug, page, body, citations in rewritten:
        before = page.content or ""
        with live.page_lock(slug):
            current = candidates.read_page(slug) or live.read_page(slug)
            if current is None or (current.content or "") != before:
                raise RuntimeError(f"page {slug} changed while it was being refreshed; retry")
            ref = next(s for s in page.sources if s.file == source)
            ref.content_hash, ref.size = digest, len(text)
            ref.ingested, ref.truncated = date.today().isoformat(), len(text) > limit
            page.content = body
            page.updated = date.today().isoformat()
            page.contradiction_note = page.unresolved_note = None
            page.lint_warnings = []
            if page.status in (LifecycleState.STALE, LifecycleState.CONTRADICTED):
                page.status = LifecycleState.DRAFT
            candidates.write_page(slug, page)
            pending_sources.hold(agent._wiki_root, slug, name, text, citations)
        result.pages_staged.append(slug)
        result.pages_updated.append(slug)
        result.removed_sentences[slug] = dropped_sentences(before, body)

    await agent._audit.record_ingest(src_hash, src_size, source, changed[0][0],
                                     result.tokens_used, 0.0)
    return True
