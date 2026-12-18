# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Pages that arrive already written (a demo, an import) carry ^[file:lines] markers but
no claim_citations rows, so the provenance view shows nothing for them."""
from __future__ import annotations

import asyncio

import pytest

from synthadoc.core.citation_backfill import backfill_claim_citations, citations_from_page
from synthadoc.storage.log import AuditDB, CITATION_EXCERPT_LEN


PAGE = """---
title: Alan Turing
status: active
---

# Alan Turing

Turing was born in London in 1912. ^[turing.txt:3-3]

- He broke the Enigma cipher at Bletchley Park. ^[turing.txt:15-17]
- Repeated claim. ^[turing.txt:15-17]

A claim with two sources. ^[turing.txt:20-21] ^[other.txt:1-2]
"""


def test_markers_become_citations_with_the_claim_line_as_excerpt():
    cites = citations_from_page(PAGE)
    assert [(c["source_file"], c["line_start"], c["line_end"]) for c in cites] == [
        ("turing.txt", 3, 3), ("turing.txt", 15, 17), ("turing.txt", 20, 21), ("other.txt", 1, 2),
    ]
    assert cites[0]["claim_excerpt"] == "Turing was born in London in 1912."
    assert cites[1]["claim_excerpt"].startswith("He broke the Enigma cipher")  # list bullet dropped
    assert "^[" not in cites[2]["claim_excerpt"]


def test_front_matter_and_malformed_markers_are_ignored():
    text = "---\nnote: ^[a.txt:1-2]\n---\nbody ^[b.txt:9-3] and ^[c.txt] and ^[d.txt:x-y]\n"
    assert citations_from_page(text) == []   # reversed range, no range, non-numeric


def test_excerpt_is_capped():
    long = "word " * 80 + "^[a.txt:1-1]"
    assert len(citations_from_page(long)[0]["claim_excerpt"]) <= CITATION_EXCERPT_LEN


def _wiki(tmp_path, pages: dict[str, str]):
    root = tmp_path / "wiki-root"
    (root / "wiki").mkdir(parents=True)
    (root / ".synthadoc").mkdir()
    for slug, body in pages.items():
        (root / "wiki" / f"{slug}.md").write_text(body, encoding="utf-8")
    return root


def _rows(root, **kw):
    db = AuditDB(root / ".synthadoc" / "audit.db")

    async def go():
        await db.init()
        return await db.list_citations(limit=500, **kw)
    return asyncio.run(go())


def test_backfill_fills_the_table_and_reports_counts(tmp_path):
    root = _wiki(tmp_path, {"alan-turing": PAGE, "plain": "# No markers here\n"})
    result = asyncio.run(backfill_claim_citations(root))
    assert (result.pages, result.citations) == (1, 4)
    rows = _rows(root, page_slug="alan-turing")
    assert len(rows) == 4
    assert {r["source_file"] for r in rows} == {"turing.txt", "other.txt"}
    assert _rows(root, page_slug="plain") == []


def test_backfill_is_idempotent(tmp_path):
    root = _wiki(tmp_path, {"alan-turing": PAGE})
    asyncio.run(backfill_claim_citations(root))
    again = asyncio.run(backfill_claim_citations(root))
    assert (again.pages, again.citations) == (0, 0)
    assert len(_rows(root)) == 4


def test_backfill_never_replaces_rows_that_ingest_wrote(tmp_path):
    root = _wiki(tmp_path, {"alan-turing": PAGE})
    db = AuditDB(root / ".synthadoc" / "audit.db")

    async def seed():
        await db.init()
        await db.record_claim_citations("alan-turing", [
            {"source_file": "real.txt", "line_start": 1, "line_end": 2, "claim_excerpt": "from ingest"}])
    asyncio.run(seed())
    result = asyncio.run(backfill_claim_citations(root))
    assert result.pages == 0
    assert [r["source_file"] for r in _rows(root)] == ["real.txt"]


def test_backfill_with_no_wiki_folder_is_a_no_op(tmp_path):
    (tmp_path / ".synthadoc").mkdir()
    result = asyncio.run(backfill_claim_citations(tmp_path))
    assert (result.pages, result.citations) == (0, 0)
