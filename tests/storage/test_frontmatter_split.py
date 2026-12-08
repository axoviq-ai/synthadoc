# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""A page's frontmatter ends at the first line that is exactly ``---``, not at the first
``---`` anywhere in the text.

A URL such as ``https://host/coso---internal-control--framework`` has three dashes in it. A
parser that split the file on the first ``---`` cut the frontmatter inside that URL, so
reading the page gave an empty status, title and sources, and the next write saved that
damage to disk. Lint then saw no sources (every citation "broken_ref"), could not promote
the page, and the lifecycle table kept saying "draft".
"""
from __future__ import annotations

from pathlib import Path

import pytest

from synthadoc.utils import split_frontmatter
from synthadoc.storage.wiki import SourceRef, WikiPage, WikiStorage

URL = "https://www.theiia.org/en/products/bookstore/coso---internal-control--integrated-framework-2013-framework"


# ------------------------------------------------------------------ the splitter itself

def test_a_plain_block_splits_into_yaml_and_body():
    fm, body = split_frontmatter("---\ntitle: A\n---\n\nBody\n")
    assert fm == "\ntitle: A\n"
    assert body == "\n\nBody\n"


def test_three_dashes_inside_a_value_do_not_end_the_block():
    text = f"---\nresource: {URL}\nstatus: draft\n---\n\nBody\n"
    fm, body = split_frontmatter(text)
    assert f"resource: {URL}" in fm and "status: draft" in fm
    assert body.strip() == "Body"


def test_a_horizontal_rule_in_the_body_stays_in_the_body():
    fm, body = split_frontmatter("---\ntitle: A\n---\n\nOne\n\n---\n\nTwo\n")
    assert fm == "\ntitle: A\n"
    assert "One" in body and "---" in body and "Two" in body


def test_an_empty_block_is_a_block():
    assert split_frontmatter("---\n---\nBody") == ("\n", "\nBody")


def test_windows_line_endings_and_trailing_spaces_on_the_fence():
    fm, body = split_frontmatter("---\r\ntitle: A\r\n---  \r\nBody\r\n")
    assert "title: A" in fm and body.strip() == "Body"


@pytest.mark.parametrize("text", [
    "no frontmatter at all",
    "---\ntitle: never closed\nBody",
    "--- not a fence\ntitle: A\n---\nBody",
    "",
])
def test_text_without_a_complete_block_gives_none(text):
    assert split_frontmatter(text) is None


# ------------------------------------------------------------------ the page store

def _page(**kw) -> WikiPage:
    base = dict(
        title="COSO Internal Control (2013)", tags=["internal control"], content="Body ^[x:1-2]\n",
        status="draft", confidence="medium", resource=URL,
        sources=[SourceRef(file=URL, hash="h", size=3, ingested="2026-12-07T22:49:13")])
    base.update(kw)
    return WikiPage(**base)


def test_a_page_whose_url_has_three_dashes_survives_a_read_write_pass(tmp_path: Path):
    store = WikiStorage(tmp_path)
    store.write_page("coso", _page())
    first = store.read_page("coso")
    assert (first.status, first.title, first.resource) == ("draft", "COSO Internal Control (2013)", URL)
    assert [s.file for s in first.sources] == [URL]

    store.write_page("coso", first)                         # any later pass: links, lint, re-ingest
    again = store.read_page("coso")
    assert (again.status, again.title, again.resource) == ("draft", "COSO Internal Control (2013)", URL)
    assert [s.file for s in again.sources] == [URL]
    assert again.content.strip() == "Body ^[x:1-2]"
    assert (tmp_path / "coso.md").read_text(encoding="utf-8").count("\n---\n") == 1


def test_three_dashes_in_a_title_or_tag_are_kept(tmp_path: Path):
    store = WikiStorage(tmp_path)
    store.write_page("t", _page(title="Plan --- phase one", tags=["a---b"], resource=None))
    page = store.read_page("t")
    assert page.title == "Plan --- phase one" and page.tags == ["a---b"]


# ------------------------------------------------------------------ the other readers

def test_the_ingest_agent_strips_a_model_written_block_even_with_dashes_in_a_value():
    from synthadoc.agents.ingest_agent import _strip_leading_frontmatter
    text = f"---\nresource: {URL}\ntitle: X\n---\n\nReal body\n"
    assert _strip_leading_frontmatter(text) == "Real body"


def test_template_helpers_split_at_the_fence(tmp_path: Path):
    from synthadoc.cli._utils import _extract_body, _extract_frontmatter_block
    text = f"---\nresource: {URL}\ntitle: X\n---\nBody\n"
    assert "resource" in _extract_frontmatter_block(text) and f"{URL}" in _extract_frontmatter_block(text)
    assert _extract_body(text).strip() == "Body"


def test_candidate_frontmatter_is_read_whole(tmp_path: Path):
    from synthadoc.cli.candidates import _read_frontmatter
    f = tmp_path / "c.md"
    f.write_text(f"---\nresource: {URL}\nstatus: draft\n---\nBody\n", encoding="utf-8")
    assert _read_frontmatter(f) == {"resource": URL, "status": "draft"}


def test_a_skill_manifest_with_three_dashes_in_its_description_loads(tmp_path: Path):
    from synthadoc.skills.registry import parse_skill_md
    (tmp_path / "SKILL.md").write_text(
        "---\nname: demo\nversion: '1'\ndescription: one --- two\n"
        "entry:\n  script: scripts/main.py\n  class: Demo\ntriggers:\n  extensions: ['.x']\n---\n\nBody\n",
        encoding="utf-8")
    assert parse_skill_md(tmp_path).description == "one --- two"
