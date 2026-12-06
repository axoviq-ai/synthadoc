# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import threading
import pytest
from synthadoc.storage.wiki import (
    WikiStorage, WikiPage, LifecycleState, clear_stale_fix_record_on_fresh_contradiction,
)


def test_write_and_read_page(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Test", tags=["ai"], content="Hello [[Other]].",
                    status="active", confidence="medium", sources=[])
    store.write_page("test", page)
    loaded = store.read_page("test")
    assert loaded is not None
    assert loaded.title == "Test"
    assert "ai" in loaded.tags
    assert "[[Other]]" in loaded.content


def test_frontmatter_in_file(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("x", WikiPage(title="X", tags=["t1"], content="body",
                     status="active", confidence="high", sources=[]))
    raw = (tmp_wiki / "wiki" / "x.md").read_text()
    assert "title: X" in raw
    assert "status: active" in raw


def test_list_pages(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    for name in ("alpha", "beta", "gamma"):
        store.write_page(name, WikiPage(title=name, tags=[], content="",
                         status="active", confidence="medium", sources=[]))
    assert set(store.list_pages()) == {"alpha", "beta", "gamma"}


def test_page_not_found_returns_none(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    assert store.read_page("nonexistent") is None


def test_write_lock_serialises_writes(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    results = []
    def write(n):
        with store.page_lock("shared"):
            results.append(n)
    threads = [threading.Thread(target=write, args=(i,)) for i in range(5)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert sorted(results) == [0, 1, 2, 3, 4]


# ── Corner cases ────────────────────────────────────────────────────────────

def test_unicode_title_and_content(tmp_wiki):
    """Pages with CJK titles and emoji in content must round-trip cleanly."""
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="游泳池维护 🏊", tags=["pool", "中文"], content="氯气含量 ppm\n🔬 测试",
                    status="active", confidence="high", sources=[])
    store.write_page("pool-zh", page)
    loaded = store.read_page("pool-zh")
    assert loaded is not None
    assert loaded.title == "游泳池维护 🏊"
    assert "氯气含量 ppm" in loaded.content
    assert "中文" in loaded.tags


def test_overwrite_page_replaces_content(tmp_wiki):
    """Writing a page twice must replace the content, not append."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("doc", WikiPage(title="v1", tags=[], content="first",
                     status="active", confidence="medium", sources=[]))
    store.write_page("doc", WikiPage(title="v2", tags=[], content="second",
                     status="active", confidence="high", sources=[]))
    loaded = store.read_page("doc")
    assert loaded is not None
    assert loaded.title == "v2"
    assert loaded.content == "second"
    assert "first" not in loaded.content


def test_empty_content_roundtrip(tmp_wiki):
    """A page with empty string content must not raise and must read back empty."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("empty", WikiPage(title="Empty", tags=[], content="",
                     status="active", confidence="low", sources=[]))
    loaded = store.read_page("empty")
    assert loaded is not None
    assert loaded.content == ""


def test_categories_roundtrip(tmp_wiki):
    """categories list must be preserved in frontmatter and read back correctly."""
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Cat Page", tags=[], content="body",
                    status="active", confidence="high", sources=[],
                    categories=["Swimming Pool", "Recently Added"])
    store.write_page("cat-page", page)
    loaded = store.read_page("cat-page")
    assert loaded is not None
    assert loaded.categories == ["Swimming Pool", "Recently Added"]


def test_categories_missing_defaults_to_empty(tmp_wiki):
    """Pages written without categories field must read back as empty list."""
    store = WikiStorage(tmp_wiki / "wiki")
    # Write raw markdown without categories in frontmatter
    (tmp_wiki / "wiki").mkdir(parents=True, exist_ok=True)
    (tmp_wiki / "wiki" / "no-cats.md").write_text(
        "---\ntitle: No Cats\ntags: []\nstatus: active\nconfidence: high\nsources: []\n---\n\nbody",
        encoding="utf-8"
    )
    loaded = store.read_page("no-cats")
    assert loaded is not None
    assert loaded.categories == []


def test_path_traversal_rejected(tmp_wiki):
    """Slugs containing path traversal sequences must raise PermissionError."""
    store = WikiStorage(tmp_wiki / "wiki")
    with pytest.raises(PermissionError):
        store.read_page("../outside")


def test_absolute_path_slug_rejected(tmp_wiki):
    """GitHub code-scanning py/path-injection: pathlib's ``/`` operator
    discards the left operand entirely when the right operand is absolute
    (``Path("/root") / "/etc/passwd"`` == ``Path("/etc/passwd")``), so a slug
    of "/etc/passwd" must not be allowed to override the wiki root.
    """
    store = WikiStorage(tmp_wiki / "wiki")
    with pytest.raises(PermissionError):
        store.read_page("/etc/passwd")


def test_embedded_separator_slug_rejected(tmp_wiki):
    """A slug is a single filename component — embedded "/" or "\\" must be
    rejected outright rather than relying solely on the post-hoc resolve()
    check, as explicit defense-in-depth against path injection.
    """
    store = WikiStorage(tmp_wiki / "wiki")
    with pytest.raises(PermissionError):
        store.read_page("sub/dir")
    with pytest.raises(PermissionError):
        store.read_page("sub\\dir")


def test_orphan_flag_roundtrip(tmp_wiki):
    """orphan=True must be written to and read from frontmatter correctly."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("orphan-page", WikiPage(title="Orphan", tags=[], content="alone",
                     status="active", confidence="low", sources=[], orphan=True))
    loaded = store.read_page("orphan-page")
    assert loaded is not None
    assert loaded.orphan is True


def test_set_page_categories_replaces_existing(tmp_wiki):
    """set_page_categories must replace, not append to, existing categories."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("p", WikiPage(title="P", tags=[], content="x",
                     status="active", confidence="medium", sources=[],
                     categories=["Old Category"]))
    store.set_page_categories("p", ["New Category"])
    loaded = store.read_page("p")
    assert loaded is not None
    assert loaded.categories == ["New Category"]
    assert "Old Category" not in loaded.categories


def test_append_to_index_no_duplicate(tmp_wiki):
    """append_to_index must not add a slug that is already linked in index.md."""
    store = WikiStorage(tmp_wiki / "wiki")
    index_path = tmp_wiki / "wiki" / "index.md"
    index_path.write_text("---\ntitle: Index\n---\n\n- [[my-page]]\n", encoding="utf-8")
    store.write_page("my-page", WikiPage(title="My Page", tags=[], content="",
                     status="active", confidence="medium", sources=[]))
    store.append_to_index("my-page", "My Page")
    content = index_path.read_text(encoding="utf-8")
    assert content.count("[[my-page]]") == 1


def test_append_to_index_creates_recently_added(tmp_wiki):
    """append_to_index must create ## Recently Added section if absent."""
    store = WikiStorage(tmp_wiki / "wiki")
    index_path = tmp_wiki / "wiki" / "index.md"
    index_path.write_text("---\ntitle: Index\n---\n\n## Some Category\n", encoding="utf-8")
    store.write_page("new-page", WikiPage(title="New Page", tags=[], content="",
                     status="active", confidence="medium", sources=[]))
    store.append_to_index("new-page", "New Page")
    content = index_path.read_text(encoding="utf-8")
    assert "## Recently Added" in content
    assert "[[new-page]]" in content


def test_concurrent_writes_to_different_pages(tmp_wiki):
    """Concurrent writes to different slugs must not interfere with each other."""
    store = WikiStorage(tmp_wiki / "wiki")
    errors = []

    def write_page(slug):
        try:
            store.write_page(slug, WikiPage(title=slug, tags=[], content=f"content-{slug}",
                             status="active", confidence="medium", sources=[]))
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=write_page, args=(f"page-{i}",)) for i in range(10)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert errors == []
    assert len(store.list_pages()) == 10


def test_all_slugs_excludes_candidates(tmp_path):
    """all_slugs() must not include pages under wiki/candidates/."""
    wiki_dir = tmp_path / "wiki"
    wiki_dir.mkdir()
    (wiki_dir / "main-page.md").write_text("---\ntitle: Main\ntags: []\nstatus: active\nconfidence: high\nsources: []\n---\n")
    cand_dir = wiki_dir / "candidates"
    cand_dir.mkdir()
    (cand_dir / "candidate-page.md").write_text("---\ntitle: Candidate\ntags: []\nstatus: active\nconfidence: low\nsources: []\n---\n")
    store = WikiStorage(wiki_dir)
    slugs = store.all_slugs()
    assert "main-page" in slugs
    assert "candidate-page" not in slugs
    assert "candidates/candidate-page" not in slugs


def test_lint_warnings_round_trip(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Test", tags=[], content="Body.",
                    status="active", confidence="high", sources=[],
                    lint_warnings=[{"claim": "Claim A", "concern": "Overstated"}])
    store.write_page("test", page)
    loaded = store.read_page("test")
    assert loaded is not None
    assert loaded.lint_warnings == [{"claim": "Claim A", "concern": "Overstated"}]


def test_lint_warnings_empty_omitted_from_yaml(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Test", tags=[], content="Body.",
                    status="active", confidence="high", sources=[])
    store.write_page("test", page)
    raw = (tmp_wiki / "wiki" / "test.md").read_text()
    assert "lint_warnings" not in raw


def test_lint_warnings_null_claim_round_trip(tmp_wiki):
    """Rate-limit failure entry (claim: null) round-trips correctly."""
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Test", tags=[], content="Body.",
                    status="active", confidence="high", sources=[],
                    lint_warnings=[{"claim": None,
                                    "concern": "adversarial-pass-skipped: rate limit"}])
    store.write_page("test", page)
    loaded = store.read_page("test")
    assert loaded is not None
    assert loaded.lint_warnings[0]["claim"] is None
    assert "rate limit" in loaded.lint_warnings[0]["concern"]


# ── OKF fields ──────────────────────────────────────────────────────────────

def test_type_resource_roundtrip(tmp_wiki):
    """type and resource fields must survive a write/read cycle."""
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Alan Turing", tags=[], content="Body.",
                    status="active", confidence="high", sources=[],
                    type="person", resource="https://example.com/turing")
    store.write_page("alan-turing", page)
    loaded = store.read_page("alan-turing")
    assert loaded is not None
    assert loaded.type == "person"
    assert loaded.resource == "https://example.com/turing"


def test_type_none_omitted_from_yaml(tmp_wiki):
    """type=None must not emit a 'type:' key in the YAML frontmatter."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("no-type", WikiPage(title="X", tags=[], content="body",
                     status="active", confidence="medium", sources=[]))
    raw = (tmp_wiki / "wiki" / "no-type.md").read_text()
    assert "type:" not in raw


def test_resource_none_omitted_from_yaml(tmp_wiki):
    """resource=None must not emit a 'resource:' key in the YAML frontmatter."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("no-resource", WikiPage(title="X", tags=[], content="body",
                     status="active", confidence="medium", sources=[]))
    raw = (tmp_wiki / "wiki" / "no-resource.md").read_text()
    assert "resource:" not in raw


def test_type_resource_missing_defaults_to_none(tmp_wiki):
    """Pages written without type/resource fields must read back as None (backward compat)."""
    store = WikiStorage(tmp_wiki / "wiki")
    (tmp_wiki / "wiki").mkdir(parents=True, exist_ok=True)
    (tmp_wiki / "wiki" / "old-page.md").write_text(
        "---\ntitle: Old\ntags: []\nstatus: active\nconfidence: high\nsources: []\n---\n\nbody",
        encoding="utf-8"
    )
    loaded = store.read_page("old-page")
    assert loaded is not None
    assert loaded.type is None
    assert loaded.resource is None


def test_superseded_by_roundtrip(tmp_wiki):
    """superseded_by must survive a write/read cycle."""
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Old CPU", tags=[], content="Body.",
                    status="archived", confidence="high", sources=[],
                    superseded_by="new-cpu")
    store.write_page("old-cpu", page)
    loaded = store.read_page("old-cpu")
    assert loaded is not None
    assert loaded.superseded_by == "new-cpu"


def test_superseded_by_none_omitted_from_yaml(tmp_wiki):
    """superseded_by=None must not emit a 'superseded_by:' key in the YAML frontmatter."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("no-replacement", WikiPage(title="X", tags=[], content="body",
                     status="active", confidence="medium", sources=[]))
    raw = (tmp_wiki / "wiki" / "no-replacement.md").read_text()
    assert "superseded_by:" not in raw


def test_superseded_by_missing_defaults_to_none(tmp_wiki):
    """Pages written without superseded_by must read back as None (backward compat)."""
    store = WikiStorage(tmp_wiki / "wiki")
    (tmp_wiki / "wiki").mkdir(parents=True, exist_ok=True)
    (tmp_wiki / "wiki" / "old-page.md").write_text(
        "---\ntitle: Old\ntags: []\nstatus: active\nconfidence: high\nsources: []\n---\n\nbody",
        encoding="utf-8"
    )
    loaded = store.read_page("old-page")
    assert loaded is not None
    assert loaded.superseded_by is None


# ── updated field ─────────────────────────────────────────────────────────────

def test_updated_roundtrip(tmp_wiki):
    """updated field must survive a write/read cycle."""
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Test", tags=[], content="body",
                    status="active", confidence="high", sources=[],
                    updated="2026-06-01")
    store.write_page("test-updated", page)
    loaded = store.read_page("test-updated")
    assert loaded is not None
    assert loaded.updated == "2026-06-01"


def test_updated_none_omitted_from_yaml(tmp_wiki):
    """updated=None must not emit an 'updated:' key in YAML frontmatter."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("no-updated", WikiPage(title="X", tags=[], content="body",
                     status="active", confidence="medium", sources=[]))
    raw = (tmp_wiki / "wiki" / "no-updated.md").read_text()
    assert "updated:" not in raw


def test_updated_missing_defaults_to_none(tmp_wiki):
    """Pages written without updated field must read back as None (backward compat)."""
    store = WikiStorage(tmp_wiki / "wiki")
    (tmp_wiki / "wiki").mkdir(parents=True, exist_ok=True)
    (tmp_wiki / "wiki" / "legacy.md").write_text(
        "---\ntitle: Legacy\ntags: []\nstatus: active\nconfidence: high\nsources: []\n---\n\nbody",
        encoding="utf-8"
    )
    loaded = store.read_page("legacy")
    assert loaded is not None
    assert loaded.updated is None


def test_read_page_with_malformed_yaml_frontmatter(tmp_wiki):
    """read_page must return a WikiPage (with empty frontmatter) when YAML is invalid.

    Previously yaml.YAMLError was unhandled and would crash the caller. The fix
    silently degrades to an empty fm dict so the page body is still accessible.
    """
    store = WikiStorage(tmp_wiki / "wiki")
    (tmp_wiki / "wiki").mkdir(parents=True, exist_ok=True)
    # YAML with a tab character in a quoted-flow-style context — triggers YAMLError
    (tmp_wiki / "wiki" / "broken.md").write_text(
        "---\ntitle: broken:\n  : invalid\n---\n\nsome body",
        encoding="utf-8"
    )
    # Must not raise; must return a WikiPage with empty/default frontmatter
    loaded = store.read_page("broken")
    assert loaded is not None
    assert isinstance(loaded, WikiPage)
    assert "some body" in loaded.content


# ---------------------------------------------------------------------------
# BUG-23 — write_page and append_to_index must use newline="\n" (no CRLF)
# ---------------------------------------------------------------------------

def test_write_page_uses_unix_line_endings(tmp_wiki):
    """BUG-23: write_page must pass newline="\\n" so no CRLF on Windows."""
    import pathlib
    from unittest.mock import patch

    store = WikiStorage(tmp_wiki / "wiki")
    (tmp_wiki / "wiki").mkdir(parents=True, exist_ok=True)
    page = WikiPage(title="T", tags=[], content="body", status="draft",
                    confidence="medium", sources=[])

    real_write_text = pathlib.Path.write_text
    calls: list = []

    def spy(self, data, *args, **kwargs):
        calls.append(kwargs)
        return real_write_text(self, data, *args, **kwargs)

    with patch.object(pathlib.Path, "write_text", spy):
        store.write_page("test-newline", page)

    assert calls, "write_text was never called"
    for kwargs in calls:
        assert kwargs.get("newline") == "\n", "write_text called without newline='\\n'"
    assert b"\r\n" not in (tmp_wiki / "wiki" / "test-newline.md").read_bytes()


def test_append_to_index_uses_unix_line_endings(tmp_wiki):
    """BUG-23: append_to_index must pass newline="\\n" so no CRLF on Windows."""
    import pathlib
    from unittest.mock import patch

    wiki_dir = tmp_wiki / "wiki"
    wiki_dir.mkdir(parents=True, exist_ok=True)
    index = wiki_dir / "index.md"
    index.write_text("# Index\n\n## Recently Added\n", encoding="utf-8")

    store = WikiStorage(wiki_dir)
    real_write_text = pathlib.Path.write_text
    calls: list = []

    def spy(self, data, *args, **kwargs):
        calls.append(kwargs)
        return real_write_text(self, data, *args, **kwargs)

    with patch.object(pathlib.Path, "write_text", spy):
        store.append_to_index("new-page", "New Page")

    assert calls, "write_text was never called"
    for kwargs in calls:
        assert kwargs.get("newline") == "\n", "write_text called without newline='\\n'"
    assert b"\r\n" not in index.read_bytes()


def test_write_page_strips_control_characters(tmp_wiki):
    # A NUL once replaced "&" in a shipped demo page ("GC\x00CS"), so grep and
    # editors treated the page as binary. Tabs and newlines are kept.
    store = WikiStorage(tmp_wiki / "wiki")
    page = WikiPage(title="Turing", tags=[], content="GC\x00CS and the Bomb\x00e\x1b.\n\tIndented",
                    status="active", confidence="high", sources=[])
    store.write_page("turing", page)
    raw = (tmp_wiki / "wiki" / "turing.md").read_bytes()
    assert b"\x00" not in raw and b"\x1b" not in raw
    assert store.read_page("turing").content == "GCCS and the Bombe.\n\tIndented"


# ── clear_stale_fix_record_on_fresh_contradiction ───────────────────────────
# Shared by lint_agent.py's adversarial-gate demotion and the manual
# POST /lifecycle/transition endpoint, so both paths into CONTRADICTED
# clear a stale last_fix_record the same way.

def _page_with_fix_record(status: str) -> WikiPage:
    return WikiPage(
        title="Suspect", tags=[], content="x", status=status, confidence="high",
        sources=[], last_fix_record={"slug": "suspect", "strategy_name": "Strategy 1"},
    )


@pytest.mark.parametrize("from_state", [LifecycleState.ACTIVE, LifecycleState.STALE])
def test_clears_fix_record_on_fresh_contradiction(from_state):
    page = _page_with_fix_record(from_state)
    clear_stale_fix_record_on_fresh_contradiction(page, from_state, LifecycleState.CONTRADICTED)
    assert page.last_fix_record is None


def test_leaves_fix_record_when_already_contradicted():
    # Not a "fresh" demotion — from_state is already contradicted.
    page = _page_with_fix_record(LifecycleState.CONTRADICTED)
    clear_stale_fix_record_on_fresh_contradiction(
        page, LifecycleState.CONTRADICTED, LifecycleState.CONTRADICTED,
    )
    assert page.last_fix_record is not None


def test_leaves_fix_record_for_non_contradiction_transitions():
    page = _page_with_fix_record(LifecycleState.ACTIVE)
    clear_stale_fix_record_on_fresh_contradiction(page, LifecycleState.ACTIVE, LifecycleState.ARCHIVED)
    assert page.last_fix_record is not None
