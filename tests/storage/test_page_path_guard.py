# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""``WikiStorage._page_path`` is where a slug becomes a path, so it is where a page path is
confined to the wiki folder.

The check is ``os.path.realpath`` followed by one ``startswith(root + os.sep)`` test, the form
CodeQL's py/path-injection query recognises. The earlier ``resolve()`` + ``relative_to()`` check
did the same job but was not recognised, so every read and write after it was reported as
reading a user-controlled path. These tests pin the behaviour so the rewrite changes nothing a
caller can see.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from synthadoc.storage.wiki import WikiPage, WikiStorage


def _page(title: str = "T") -> WikiPage:
    return WikiPage(title=title, tags=[], content="Body.\n", status="active",
                    confidence="high", sources=[])


def test_a_slug_becomes_a_file_directly_inside_the_real_wiki_folder(tmp_path: Path):
    root = tmp_path / "wiki"
    store = WikiStorage(root)
    got = os.path.normcase(str(store._page_path("alpha")))
    want = os.path.normcase(os.path.join(os.path.realpath(root), "alpha.md"))
    assert got == want


def test_a_wiki_folder_reached_through_a_link_still_works(tmp_path: Path, link_to):
    real = tmp_path / "real-wiki"
    real.mkdir()
    link_to(tmp_path / "wiki-link", real)
    store = WikiStorage(tmp_path / "wiki-link")

    store.write_page("alpha", _page("Alpha"))

    assert (real / "alpha.md").exists()
    assert store.page_exists("alpha")
    assert store.read_page("alpha").title == "Alpha"
    assert store.list_pages() == ["alpha"]


def test_a_page_entry_that_is_a_link_to_outside_the_wiki_is_refused(tmp_path: Path, link_to):
    root = tmp_path / "wiki"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    store = WikiStorage(root)
    link_to(root / "evil.md", outside)             # a page name that leads out of the wiki

    for call in (lambda: store.read_page("evil"),
                 lambda: store.page_exists("evil"),
                 lambda: store.write_page("evil", _page())):
        with pytest.raises(PermissionError, match="outside wiki root"):
            call()


def test_a_sibling_folder_that_shares_the_wikis_name_is_not_inside_it(tmp_path: Path, link_to):
    root = tmp_path / "wiki"
    sibling = tmp_path / "wiki-evil"
    sibling.mkdir()
    store = WikiStorage(root)
    link_to(root / "x.md", sibling)
    with pytest.raises(PermissionError):
        store.read_page("x")


# The lock file is a path built from the slug too: ``root/.{slug}.lock``. It used to be built
# with no check, so a slug such as "/../escaped" made a lock file *outside* the wiki folder
# before any page read had a chance to refuse the slug.

def test_a_page_lock_for_a_normal_slug_lives_inside_the_wiki(tmp_path: Path):
    root = tmp_path / "wiki"
    store = WikiStorage(root)
    with store.page_lock("alpha"):
        assert (root / ".alpha.lock").exists()


@pytest.mark.parametrize("slug", ["/../escaped", "..\\escaped", "../escaped", "a/b"])
def test_a_page_lock_for_a_slug_with_a_separator_is_refused_and_creates_nothing(tmp_path, slug):
    root = tmp_path / "wiki"
    store = WikiStorage(root)
    with pytest.raises(PermissionError):
        with store.page_lock(slug):
            pass
    assert not (tmp_path / "escaped.lock").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["wiki"]
    assert list(root.iterdir()) == []


def test_update_page_with_a_bad_slug_is_refused_before_a_lock_is_made(tmp_path: Path):
    store = WikiStorage(tmp_path / "wiki")
    with pytest.raises(PermissionError):
        store.update_page("/../escaped", lambda page: None)
    assert [p.name for p in tmp_path.iterdir()] == ["wiki"]


# On Windows, ``os.path.realpath`` of a file that something else holds open comes back in the
# extended-length form (``\\?\C:\...``) while the folder it is in comes back plain (``C:\...``),
# so a plain startswith test wrongly called the file "outside the wiki". That refused a page read
# or a lock at exactly the moment another thread was writing the page.

def test_the_extended_length_prefix_does_not_make_an_inside_path_look_outside(tmp_path, monkeypatch):
    """The prefix, wherever it comes from, is not a difference in where the file is."""
    from synthadoc.utils import confined_path
    root = tmp_path / "wiki"
    root.mkdir()
    page = root / "p.md"
    page.write_text("x", encoding="utf-8")
    real_realpath = os.path.realpath

    def prefixed(p, *a, **k):
        out = real_realpath(p, *a, **k)
        return ("\\\\?\\" + out) if str(p).endswith("p.md") and os.name == "nt" else out

    monkeypatch.setattr(os.path, "realpath", prefixed)
    assert confined_path(page, root).endswith("p.md")
    assert not confined_path(page, root).startswith("\\\\?\\")


@pytest.mark.parametrize("slug", ["../victim", "a/b", "a\\b", "..\\..\\victim"])
def test_a_slug_with_a_path_separator_is_still_refused_before_any_path_is_built(tmp_path, slug):
    store = WikiStorage(tmp_path / "wiki")
    with pytest.raises(PermissionError, match="path separator"):
        store._page_path(slug)
