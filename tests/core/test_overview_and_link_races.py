# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Promoting several candidates at once must not break the overview refresh.

Each ``POST /candidates/{slug}/promote`` queues its own link pass, which runs in a worker
thread and rewrites neighbouring pages. Promoting seven candidates in a second ran seven
passes at the same time, plus the overview refresh, which reads the ten newest pages. On
Windows, opening a file at the instant another thread replaces it raises PermissionError;
the writer retries that, the overview reader did not, so the refresh failed with a traceback
and wiki/overview.md stayed stale. Concurrent passes also read-modify-write the same pages,
so one could overwrite another's links.

Fixed two ways: link passes run one at a time, and the overview reads each page with a short
retry and leaves out a page that stays locked instead of giving up on the whole overview.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from synthadoc.agents import ingest_agent
from synthadoc.config import load_config
from synthadoc.core.orchestrator import Orchestrator


class _Provider:
    def __init__(self):
        self.prompts: list[str] = []

    async def complete(self, messages, **kwargs):
        self.prompts.append(messages[0].content)
        return SimpleNamespace(text="An overview.")


def _wiki(tmp_path: Path, slugs=("alpha", "beta")) -> Path:
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    for s in slugs:
        (wiki / f"{s}.md").write_text(f"---\ntitle: {s}\n---\n\nBody of {s}\n", encoding="utf-8")
    return wiki


def _locked_reads(monkeypatch, name: str, failures: int | None):
    """Make reading *name* raise PermissionError *failures* times (None: every time)."""
    real = Path.read_text
    state = {"left": failures}

    def read_text(self, *a, **k):
        if self.name == name and (state["left"] is None or state["left"] > 0):
            if state["left"] is not None:
                state["left"] -= 1
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_text)


# ------------------------------------------------------------------ the overview reader

async def test_a_page_locked_for_a_moment_is_still_in_the_overview(tmp_path, monkeypatch):
    wiki = _wiki(tmp_path)
    _locked_reads(monkeypatch, "alpha.md", failures=2)
    provider = _Provider()

    await ingest_agent._regenerate_overview(wiki, provider)

    assert (wiki / "overview.md").exists()
    assert "alpha:" in provider.prompts[0] and "beta:" in provider.prompts[0]


async def test_a_page_that_stays_locked_is_left_out_not_fatal(tmp_path, monkeypatch):
    wiki = _wiki(tmp_path)
    _locked_reads(monkeypatch, "alpha.md", failures=None)
    provider = _Provider()

    await ingest_agent._regenerate_overview(wiki, provider)      # must not raise

    assert (wiki / "overview.md").exists()
    assert "beta:" in provider.prompts[0] and "alpha:" not in provider.prompts[0]


async def test_a_page_deleted_while_the_overview_is_listing_is_skipped(tmp_path, monkeypatch):
    wiki = _wiki(tmp_path)
    real_stat = Path.stat

    def stat(self, *a, **k):
        if self.name == "alpha.md":
            raise FileNotFoundError(2, "gone", str(self))
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", stat)
    provider = _Provider()
    await ingest_agent._regenerate_overview(wiki, provider)
    assert (wiki / "overview.md").exists()


# ------------------------------------------------------------------ the link passes

@pytest.fixture
async def orch(tmp_wiki):
    cfg = load_config()
    cfg.ingest.link_on_promote = True
    async with Orchestrator(wiki_root=tmp_wiki, config=cfg) as o:
        yield o


async def test_link_passes_started_together_run_one_at_a_time(orch, monkeypatch):
    active = {"now": 0, "max": 0}
    guard = threading.Lock()

    def fake_pass(store, search, slugs, **kwargs):
        with guard:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.05)
        with guard:
            active["now"] -= 1
        return SimpleNamespace(pages_changed=0)

    monkeypatch.setattr("synthadoc.agents.link_pass.link_promoted_pages", fake_pass)

    await asyncio.gather(*(orch.link_promoted_pages([f"s{i}"]) for i in range(6)))

    assert active["max"] == 1


async def test_one_failed_link_pass_does_not_stop_the_next(orch, monkeypatch):
    calls: list[list[str]] = []

    def fake_pass(store, search, slugs, **kwargs):
        calls.append(list(slugs))
        if slugs == ["bad"]:
            raise RuntimeError("boom")
        return SimpleNamespace(pages_changed=0)

    monkeypatch.setattr("synthadoc.agents.link_pass.link_promoted_pages", fake_pass)

    await asyncio.gather(orch.link_promoted_pages(["bad"]), orch.link_promoted_pages(["good"]))

    assert sorted(calls) == [["bad"], ["good"]]


# ------------------------------------------------------------------ the retry helper's own guard
# read_text_retry takes the folder the file must be in, and refuses anything else. It is a
# shared helper, so it must not be a way to read an arbitrary path if a caller ever passes
# one in from a request (CodeQL py/path-injection); today's callers already validate slugs.

def test_read_text_retry_reads_a_file_inside_its_root(tmp_path):
    from synthadoc.utils import read_text_retry
    (tmp_path / "a.md").write_text("hello", encoding="utf-8")
    assert read_text_retry(tmp_path / "a.md", tmp_path) == "hello"


def test_read_text_retry_refuses_a_file_outside_its_root(tmp_path):
    from synthadoc.utils import read_text_retry
    root = tmp_path / "wiki"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    with pytest.raises(PermissionError):
        read_text_retry(tmp_path / "secret.txt", root)
    with pytest.raises(PermissionError):
        read_text_retry(root / ".." / "secret.txt", root)
    with pytest.raises(PermissionError):                       # a sibling that shares the prefix
        (tmp_path / "wiki-evil").mkdir()
        (tmp_path / "wiki-evil" / "x.md").write_text("x", encoding="utf-8")
        read_text_retry(tmp_path / "wiki-evil" / "x.md", root)


# ------------------------------------------------------------------ the page reader itself
# The promote request moves a candidate into wiki/ while a link pass from an earlier promote
# is reading every page. The pass died at the first page it could not open, so none of the
# promoted pages got their links and the log showed a traceback.

def _store_with(tmp_path: Path, pages: dict[str, tuple[str, str]]):
    from synthadoc.storage.wiki import WikiPage, WikiStorage
    store = WikiStorage(tmp_path / "wiki")
    (tmp_path / "wiki").mkdir(exist_ok=True)
    for slug, (title, text) in pages.items():
        store.write_page(slug, WikiPage(title=title, tags=[], content=text, status="active",
                                        confidence="high", sources=[]))
    return store


def test_read_page_retries_a_page_that_is_locked_for_a_moment(tmp_path, monkeypatch):
    store = _store_with(tmp_path, {"p": ("P", "Body of p.")})
    _locked_reads(monkeypatch, "p.md", failures=2)
    assert store.read_page("p").title == "P"


def test_read_page_still_raises_when_the_page_stays_locked(tmp_path, monkeypatch):
    store = _store_with(tmp_path, {"p": ("P", "Body of p.")})
    _locked_reads(monkeypatch, "p.md", failures=None)
    with pytest.raises(PermissionError):
        store.read_page("p")


def test_a_link_pass_skips_a_page_it_cannot_read_and_links_the_rest(tmp_path, monkeypatch):
    from synthadoc.agents.link_pass import RELATED_MARKER, link_promoted_pages
    from synthadoc.storage.search import HybridSearch
    store = _store_with(tmp_path, {
        "spaced-retrieval": ("Spaced Retrieval Practice",
                             "Spaced retrieval practice schedules memory recall tests over growing "
                             "intervals. Retrieval practice strengthens long term memory."),
        "spacing-effect": ("Spacing Effect",
                           "The spacing effect shows memory improves when study sessions are "
                           "spaced. Spacing and retrieval practice work together for long term memory."),
        "locked-page": ("Locked", "Held open by another program for a long time."),
    })
    search = HybridSearch(store, tmp_path / "embeddings.db")
    _locked_reads(monkeypatch, "locked-page.md", failures=None)

    result = link_promoted_pages(store, search, ["spaced-retrieval", "spacing-effect"])  # must not raise

    assert result.pages_changed >= 1
    assert RELATED_MARKER in (tmp_path / "wiki" / "spaced-retrieval.md").read_text(encoding="utf-8")
