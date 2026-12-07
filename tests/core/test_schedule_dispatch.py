# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""build_ingest_payload / expand_batch_sources / build_lint_payload: the shared payload
builders POST /jobs/ingest, POST /jobs/lint and the scheduler's in-process dispatch all use."""
from __future__ import annotations

import os

import pytest

from synthadoc.core.schedule_dispatch import (
    BatchDirectoryNotFound, BatchDirectoryOutsideWiki, build_ingest_payload,
    build_lint_payload, expand_batch_sources,
)


# ------------------------------------------------------------------
# build_ingest_payload
# ------------------------------------------------------------------

def test_vault_relative_path_resolved_against_wiki_root(tmp_path):
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "raw_sources" / "a.pdf").write_bytes(b"x")
    payload = build_ingest_payload("raw_sources/a.pdf", tmp_path)
    assert payload["source"] == str((tmp_path / "raw_sources" / "a.pdf").resolve())


def test_url_passed_through_unchanged(tmp_path):
    payload = build_ingest_payload("https://example.com/page?x=1", tmp_path)
    assert payload["source"] == "https://example.com/page?x=1"


def test_backslash_url_normalised(tmp_path):
    payload = build_ingest_payload(r"https:\example.com\path", tmp_path)
    assert payload["source"] == "https://example.com/path"


def test_search_intent_phrase_passed_through(tmp_path):
    payload = build_ingest_payload("search for: Alan Turing", tmp_path)
    assert payload["source"] == "search for: Alan Turing"


def test_force_and_options_in_payload(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"x")
    payload = build_ingest_payload("a.pdf", tmp_path, force=True, max_results=5,
                                   max_source_chars=128000)
    assert payload["force"] is True
    assert payload["max_results"] == 5
    assert payload["max_source_chars"] == 128000


def test_options_omitted_when_none(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"x")
    payload = build_ingest_payload("a.pdf", tmp_path)
    assert "max_results" not in payload
    assert "max_source_chars" not in payload
    assert payload["force"] is False


# ------------------------------------------------------------------
# expand_batch_sources
# ------------------------------------------------------------------

def test_expand_batch_sources_finds_supported_files(tmp_path):
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "raw_sources" / "a.pdf").write_bytes(b"x")
    (tmp_path / "raw_sources" / "b.txt").write_bytes(b"x")
    (tmp_path / "raw_sources" / "ignore.exe").write_bytes(b"x")
    (tmp_path / "raw_sources" / "template-c.md").write_bytes(b"x")
    sources = expand_batch_sources(tmp_path, "raw_sources")
    names = {os.path.basename(s) for s in sources}
    assert names == {"a.pdf", "b.txt"}


def test_expand_batch_sources_resolves_against_wiki_root_not_cwd(tmp_path, monkeypatch):
    """The subprocess path got this for free from its cwd — an in-process call has none,
    so it must resolve the batch directory against wiki_root explicitly (rev. 3 point 2)."""
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "raw_sources" / "a.pdf").write_bytes(b"x")
    # tmp_path.parent is pytest's whole-session tmp root, shared by every test — a bare
    # name here would risk colliding with some other test's own directory of the same
    # name, so anchor it to this test's own (pytest-guaranteed-unique) tmp_path.name.
    other_dir = tmp_path.parent / (tmp_path.name + "-elsewhere")
    other_dir.mkdir(exist_ok=True)
    monkeypatch.chdir(other_dir)
    sources = expand_batch_sources(tmp_path, "raw_sources")
    assert len(sources) == 1
    assert "elsewhere" not in sources[0]


def test_batch_directory_outside_wiki_raises(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside_dir")
    outside.mkdir(exist_ok=True)
    rel = "../" + outside.name
    with pytest.raises(BatchDirectoryOutsideWiki):
        expand_batch_sources(tmp_path, rel)


def test_nonexistent_batch_directory_raises_not_silent_success(tmp_path):
    """A --batch directory that doesn't exist must not read as "0 files found,
    success" (Peter's review) — it's a distinct failure from resolving outside the wiki."""
    with pytest.raises(BatchDirectoryNotFound):
        expand_batch_sources(tmp_path, "raw_sources_typo")


def test_symlinked_directory_pointing_outside_wiki_raises(tmp_path, link_to):
    outside = tmp_path.parent / (tmp_path.name + "-outside_target")
    outside.mkdir(exist_ok=True)
    (outside / "secret.pdf").write_bytes(b"x")
    link_to(tmp_path / "raw_sources", outside)
    with pytest.raises(BatchDirectoryOutsideWiki):
        expand_batch_sources(tmp_path, "raw_sources")


def test_symlinked_file_pointing_outside_wiki_is_skipped_not_followed(tmp_path, link_to):
    """A directory genuinely inside the wiki can still contain a link to something outside
    it — the per-file check (not just the directory check) must catch this.

    Windows cannot make a file symlink without a privilege, so there the link is a
    directory junction inside the wiki: the file under it is found by the scan inside the
    wiki, and only its real path is outside, which is the same per-file case."""
    outside = tmp_path.parent / (tmp_path.name + "-outside_target")
    outside.mkdir(exist_ok=True)
    (outside / "secret.pdf").write_bytes(b"x")
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "raw_sources" / "legit.pdf").write_bytes(b"x")
    try:
        (tmp_path / "raw_sources" / "linked.pdf").symlink_to(outside / "secret.pdf")
    except OSError:                       # Windows without the privilege
        link_to(tmp_path / "raw_sources" / "linked_dir", outside)
    sources = expand_batch_sources(tmp_path, "raw_sources")
    names = {os.path.basename(s) for s in sources}
    assert names == {"legit.pdf"}


# ------------------------------------------------------------------
# build_lint_payload
# ------------------------------------------------------------------

def test_lint_payload_defaults():
    payload = build_lint_payload("all", auto_resolve=False, adversarial=True, lifecycle=True)
    assert payload == {"scope": "all", "auto_resolve": False, "adversarial": True,
                       "lifecycle": True}
    assert "check_url_availability" not in payload


def test_lint_payload_flags():
    payload = build_lint_payload("orphans", auto_resolve=True, adversarial=False,
                                 lifecycle=False, check_url_availability=True)
    assert payload == {
        "scope": "orphans", "auto_resolve": True, "adversarial": False, "lifecycle": False,
        "check_url_availability": True,
    }
