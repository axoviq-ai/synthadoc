# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Cross-link pages that were promoted together, so a batch import is not all orphans.

With staging on, every source of a batch is decided while the wiki holds only the
template pages, and the ingest prompt may only link pages that already exist. So no
page of the batch links to another one, and lint reports nearly every page as an
orphan. This pass runs after promotion, when all the pages exist together.

It uses the wiki's own search, not an LLM: no extra cost, and a link can only point
at a page that exists. Each promoted page gets a short list of related pages, and
each of those pages links back, because an orphan needs an inbound link. Links go
in a marked "Related" section at the end of the page and the body is never edited.
The pass is idempotent: a link that is already on the page is not added again.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from rank_bm25 import BM25Okapi

from synthadoc.storage.search import HybridSearch, page_search_text
from synthadoc.storage.wiki import LifecycleState, SYSTEM_PAGE_SLUGS

if TYPE_CHECKING:  # pragma: no cover
    from synthadoc.storage.wiki import WikiPage, WikiStorage

logger = logging.getLogger(__name__)

RELATED_HEADING = "## Related"
RELATED_MARKER = "<!-- synthadoc:related -->"

# Only pages in circulation are linked to or from. Archived pages are retired, and a
# contradicted page is in dispute, so neither should gain new inbound links. Drafts
# count: pages are promoted as drafts and only become active at the next lint run, so
# at promote time a batch is nothing but drafts.
_LINKABLE_STATES = frozenset(
    {LifecycleState.ACTIVE, LifecycleState.DRAFT, LifecycleState.STALE, ""})

# A related page must score at least this fraction of the best match for the same
# page, so a long tail of weak matches is not linked just to fill the quota.
_MIN_RELATIVE_SCORE = 0.3
_QUERY_BODY_WORDS = 60

_BULLET_RE = re.compile(r"^\s*[-*+]\s+\[\[")


@dataclass
class LinkPassResult:
    # page slug -> the slugs that were added to its Related section
    added: dict[str, list[str]] = field(default_factory=dict)

    @property
    def pages_changed(self) -> int:
        return len(self.added)

    @property
    def links_added(self) -> int:
        return sum(len(v) for v in self.added.values())


def _links_to(content: str, slug: str) -> bool:
    """True when *content* already has a [[slug]], [[slug|alias]] or [[slug#anchor]]."""
    return re.search(r"\[\[" + re.escape(slug) + r"(?:[|#][^\]]*)?\]\]", content) is not None


def add_related_links(content: str, targets: list[tuple[str, str]]) -> str:
    """Return *content* with a Related bullet for each (slug, title) not yet linked.

    Bullets go under the synthadoc marker when the page has one, otherwise in a
    new "Related" section at the end. The rest of the page is left untouched.
    """
    bullets = [f"- [[{slug}]] — {title}" for slug, title in targets
               if not _links_to(content, slug)]
    if not bullets:
        return content

    if RELATED_MARKER in content:
        lines = content.split("\n")
        at = next(i for i, line in enumerate(lines) if RELATED_MARKER in line)
        end = at + 1
        while end < len(lines) and _BULLET_RE.match(lines[end]):
            end += 1
        lines[end:end] = bullets
        return "\n".join(lines)

    return content.rstrip("\n") + f"\n\n{RELATED_HEADING}\n{RELATED_MARKER}\n" + "\n".join(bullets) + "\n"


def _query_terms(page: "WikiPage") -> list[str]:
    body = " ".join((page.content or "").split()[:_QUERY_BODY_WORDS])
    return [t for t in [page.title or "", *(page.tags or []), body] if t]


def _is_linkable(page: "WikiPage | None") -> bool:
    return page is not None and (page.status or "") in _LINKABLE_STATES


class _RelatedIndex:
    """BM25 over every linkable page, drafts included.

    The wiki's query index deliberately holds only active and stale pages, so drafts
    cannot answer queries. A page that has just been promoted is still a draft until
    the next lint run, so the query index cannot see it. This pass needs the opposite
    view, so it builds its own small index and leaves the query index alone.
    """

    def __init__(self, store: "WikiStorage") -> None:
        self.pages: dict[str, "WikiPage"] = {}
        self._slugs: list[str] = []
        self._docs: list[list[str]] = []
        for slug in store.list_pages():
            if slug in SYSTEM_PAGE_SLUGS:
                continue
            try:
                page = store.read_page(slug)
            except OSError as exc:
                # Locked past the reader's retry, or moved or deleted since it was listed (a
                # promote request is moving candidates in as this runs). One such page must not
                # cost the whole pass; it is just not linked this time.
                logger.warning("link pass: leaving %s out, it could not be read (%s)", slug, exc)
                continue
            if not _is_linkable(page):
                continue
            self.pages[slug] = page
            self._slugs.append(slug)
            self._docs.append(HybridSearch._tokenize(page_search_text(page)))
        self._bm25 = BM25Okapi(self._docs) if self._docs else None

    def related(self, slug: str, top_n: int) -> list[tuple[str, float]]:
        """The (slug, score) of the pages closest to *slug*, best first."""
        if self._bm25 is None or slug not in self.pages:
            return []
        query = HybridSearch._tokenize(" ".join(_query_terms(self.pages[slug])))
        scores = list(self._bm25.get_scores(query))
        if not any(s > 0 for s in scores):
            # BM25 IDF breaks down on a tiny corpus; fall back to normalised term frequency.
            wanted = set(query)
            scores = [sum(1 for t in doc if t in wanted) / max(len(doc), 1) for doc in self._docs]
        ranked = sorted(((s, sc) for s, sc in zip(self._slugs, scores) if s != slug and sc > 0),
                        key=lambda pair: pair[1], reverse=True)
        return ranked[:top_n]


def link_promoted_pages(
    store: "WikiStorage",
    search: "HybridSearch",
    slugs: list[str],
    *,
    max_per_page: int = 3,
) -> LinkPassResult:
    """Link each of *slugs* to its closest pages, and each of those back to it.

    *search* is only used to drop the query index's cache after pages are written.
    """
    result = LinkPassResult()
    if max_per_page <= 0 or not slugs:
        return result

    index = _RelatedIndex(store)
    titles: dict[str, str] = {}

    def _title(slug: str) -> str:
        page = index.pages[slug]
        return titles.setdefault(slug, page.title or slug.replace("-", " ").title())

    # slug -> {target slug, ...}; every pair is recorded in both directions
    wanted: dict[str, dict[str, None]] = {}

    for slug in slugs:
        hits = index.related(slug, top_n=max_per_page + 6)
        if not hits:
            continue
        floor = hits[0][1] * _MIN_RELATIVE_SCORE
        for target, score in hits[:max_per_page]:
            if score < floor:
                break
            wanted.setdefault(slug, {})[target] = None
            wanted.setdefault(target, {})[slug] = None

    for slug, targets in wanted.items():
        pairs = [(t, _title(t)) for t in targets]
        added: list[str] = []

        def _apply(page: "WikiPage", _pairs=pairs, _added=added) -> None:
            updated = add_related_links(page.content or "", _pairs)
            if updated != (page.content or ""):
                _added.extend(t for t, _ in _pairs if not _links_to(page.content or "", t))
                page.content = updated

        try:
            store.update_page(slug, _apply)
        except OSError as exc:
            logger.warning("link pass: could not update %s (%s)", slug, exc)
            continue
        if added:
            result.added[slug] = added

    if result.added:
        search.invalidate_index()
    logger.info("link pass: %d page(s) updated, %d link(s) added (from %d promoted page(s))",
                result.pages_changed, result.links_added, len(slugs))
    return result
