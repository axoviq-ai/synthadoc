# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""A contributor may refresh a URL; the held source text follows the review decision."""
import pytest

from synthadoc.core import pending_sources
from synthadoc.storage.wiki import WikiPage, WikiStorage

from tests.auth.test_forced_ingest_scope import client_and_keys  # noqa: F401  (fixture)

URL = "https://example.com/doc"


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    async def nothing(*args, **kwargs):
        return None
    for name in ("refresh_overview", "link_promoted_pages"):
        monkeypatch.setattr(f"synthadoc.core.orchestrator.Orchestrator.{name}", nothing)


def _post(client, headers, source=URL, **extra):
    return client.post("/jobs/ingest", json={"source": source, **extra}, headers=headers)


def test_a_contributor_may_refresh(client_and_keys):  # noqa: F811
    client, heads = client_and_keys
    job = _post(client, heads["contributor"], refresh=True)
    assert job.status_code == 200
    queued = client.get(f"/jobs/{job.json()['job_id']}", headers=heads["contributor"]).json()
    assert queued["payload"]["refresh"] is True


@pytest.mark.parametrize("source,extra", [
    (URL, {"refresh": True, "force": True}),
    ("notes.md", {"refresh": True}),
])
def test_refresh_is_refused_with_force_or_without_a_url(client_and_keys, source, extra):  # noqa: F811
    client, heads = client_and_keys
    assert _post(client, heads["operator"], source, **extra).status_code == 400


def _waiting(tmp_wiki, slug):
    WikiStorage(tmp_wiki / "wiki" / "candidates").write_page(slug, WikiPage(
        title=slug, tags=[], content=f"# {slug}", status="draft", confidence="medium",
        created="2026-01-01", sources=[]))
    pending_sources.hold(tmp_wiki, slug, "doc", "NEW TEXT", [])


@pytest.mark.parametrize("path,applied", [
    ("/candidates/{}/promote", True), ("/candidates/promote-all", True),
    ("/candidates/{}/discard", False), ("/candidates/discard-all", False),
])
def test_held_text_follows_the_decision(client_and_keys, tmp_wiki, path, applied):  # noqa: F811
    client, heads = client_and_keys
    _waiting(tmp_wiki, "doc-page")
    assert client.post(path.format("doc-page"), headers=heads["operator"]).status_code == 200
    live = tmp_wiki / ".synthadoc" / "extracted" / "doc.txt"
    assert live.exists() is applied
    assert not (tmp_wiki / ".synthadoc" / "extracted" / "pending" / "doc-page").exists()


def test_promote_all_moves_every_page_before_recording_citations(client_and_keys, tmp_wiki,  # noqa: F811
                                                                 monkeypatch):
    client, heads = client_and_keys
    for slug in ("one", "two"):
        _waiting(tmp_wiki, slug)
        pending_sources.hold(tmp_wiki, slug, slug, "NEW", [{
            "source_file": slug, "line_start": 1, "line_end": 1, "claim_excerpt": "c"}])
    still_waiting = []

    async def record(self, slug, citations):
        still_waiting.append(len(list((tmp_wiki / "wiki" / "candidates").glob("*.md"))))

    monkeypatch.setattr("synthadoc.storage.log.AuditDB.record_claim_citations", record)
    assert client.post("/candidates/promote-all", headers=heads["operator"]).status_code == 200
    assert still_waiting == [0, 0]
