# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Fill claim_citations from the ^[file:lines] markers already in a wiki's pages.

Ingest writes claim_citations as it builds a page. A page that arrives already written (a
bundled demo, an imported wiki) carries its markers but has no rows, so the provenance view
shows nothing for it. This reads the markers back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from synthadoc.agents.citations import CITATION_RE
from synthadoc.storage.log import AuditDB, CITATION_EXCERPT_LEN

_FRONT_MATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.DOTALL)
_LEAD_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+|>\s*)+")


@dataclass
class BackfillResult:
    pages: int = 0
    citations: int = 0


def citations_from_page(content: str) -> list[dict]:
    """Citations for every well-formed marker in *content*, in page order.

    The excerpt is the claim line the marker sits on, with markers and any list or heading
    lead-in removed. Front matter, reversed ranges and repeats of one range are skipped.
    """
    body = _FRONT_MATTER_RE.sub("", content, count=1)
    seen: set[tuple[str, int, int]] = set()
    cites: list[dict] = []
    for line in body.splitlines():
        markers = list(CITATION_RE.finditer(line))
        if not markers:
            continue
        excerpt = _LEAD_RE.sub("", CITATION_RE.sub("", line)).strip()[:CITATION_EXCERPT_LEN]
        for m in markers:
            key = (m.group(1), int(m.group(2)), int(m.group(3)))
            if key[1] > key[2] or key in seen:
                continue
            seen.add(key)
            cites.append({"source_file": key[0], "line_start": key[1],
                          "line_end": key[2], "claim_excerpt": excerpt})
    return cites


async def backfill_claim_citations(wiki_root: Path) -> BackfillResult:
    """Record citations for each page that has markers and no rows yet.

    A page that already has rows (written by ingest) is left alone, so running this twice,
    or on a wiki that was ingested normally, changes nothing.
    """
    wiki_root = Path(wiki_root)
    result = BackfillResult()
    wiki_dir = wiki_root / "wiki"
    if not wiki_dir.is_dir():
        return result
    audit = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit.init()
    for page in sorted(wiki_dir.glob("*.md")):
        cites = citations_from_page(page.read_text(encoding="utf-8"))
        if not cites or await audit.count_citations(page_slug=page.stem):
            continue
        await audit.record_claim_citations(page.stem, cites)
        result.pages += 1
        result.citations += len(cites)
    return result
