# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Reading staged pages and deciding on them, as the web review view does."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
PAGE = """---
title: Generations of Computing
confidence: medium
created: '2026-12-12T18:50:33'
status: draft
sources:
- file: https://example.com/video
- file: raw_sources/notes.txt
---
# Generations

Vacuum tubes came first.
"""


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


def _stage(wiki, slug="generations", text=PAGE):
    folder = wiki / "wiki" / "candidates"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{slug}.md"
    path.write_bytes(text.encode("utf-8"))
    return path


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    """Promoting queues an overview refresh and a link pass; both would call a model."""
    async def nothing(*_args, **_kwargs):
        return None
    for name in ("refresh_overview", "link_promoted_pages"):
        monkeypatch.setattr(f"synthadoc.core.orchestrator.Orchestrator.{name}", nothing)


@pytest.fixture
def client(tmp_wiki, home):
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as c:
        yield c


def test_read_masks_secret_parameters_in_sources(client, tmp_wiki):
    _stage(tmp_wiki, text=PAGE.replace(
        "https://example.com/video", "https://example.com/v?api_key=CANARY&x=1"))
    page = client.get("/candidates/generations").json()
    assert page["sources"] == ["https://example.com/v?api_key=[REDACTED]&x=1",
                               "raw_sources/notes.txt"]


def test_read_lists_a_source_without_a_file_key(client, tmp_wiki):
    _stage(tmp_wiki, text=PAGE.replace(
        "- file: raw_sources/notes.txt", "- note: no file here\n- just a string"))
    assert client.get("/candidates/generations").json()["sources"] == ["https://example.com/video"]


def test_read_returns_body_sources_and_version(client, tmp_wiki):
    path = _stage(tmp_wiki)
    page = client.get("/candidates/generations").json()
    assert page == {
        "slug": "generations", "title": "Generations of Computing", "confidence": "medium",
        "created": "2026-12-12T18:50:33", "replaces_existing": False,
        "sources": ["https://example.com/video", "raw_sources/notes.txt"],
        "body": "# Generations\n\nVacuum tubes came first.\n", "version": _digest(path),
    }


def test_replaces_existing_is_true_only_when_the_page_is_in_the_wiki(client, tmp_wiki):
    _stage(tmp_wiki, "new-page")
    _stage(tmp_wiki, "known-page")
    (tmp_wiki / "wiki" / "known-page.md").write_text(PAGE, encoding="utf-8")
    listed = {c["slug"]: c["replaces_existing"] for c in client.get("/candidates").json()}
    assert listed == {"new-page": False, "known-page": True}
    assert client.get("/candidates/known-page").json()["replaces_existing"] is True
    assert client.get("/candidates/new-page").json()["replaces_existing"] is False


@pytest.mark.parametrize("action", ["promote", "discard"])
def test_a_stale_version_is_refused_and_the_files_are_unchanged(client, tmp_wiki, action):
    path = _stage(tmp_wiki)
    read = client.get("/candidates/generations").json()["version"]
    path.write_bytes((PAGE + "\nStaged again.\n").encode("utf-8"))
    response = client.post(f"/candidates/generations/{action}", json={"version": read})
    assert response.status_code == 409
    assert response.json() == {"detail": "This page changed since you opened it."}
    assert path.exists()
    assert not (tmp_wiki / "wiki" / "generations.md").exists()


@pytest.mark.parametrize("with_version", [True, False])
def test_the_current_version_and_no_body_both_promote(client, tmp_wiki, with_version):
    path = _stage(tmp_wiki)
    body = {"json": {"version": _digest(path)}} if with_version else {}
    assert client.post("/candidates/generations/promote", **body).status_code == 200
    assert (tmp_wiki / "wiki" / "generations.md").exists() and not path.exists()


@pytest.mark.parametrize("text", [
    "no front matter at all\n",
    "---\ntitle: [unclosed\n---\nbody\n",
    "---\n- a list, not a mapping\n---\nbody\n",
    "---\ntitle: 冯诺依曼\nsources: not-a-list\n---\nbody\n",
])
def test_broken_front_matter_and_non_ascii_names_list_and_open(client, tmp_wiki, text):
    _stage(tmp_wiki, "冯诺依曼-架构", text)
    assert [c["slug"] for c in client.get("/candidates").json()] == ["冯诺依曼-架构"]
    page = client.get("/candidates/冯诺依曼-架构")
    assert page.status_code == 200
    assert page.json()["sources"] == []
    assert page.json()["body"].strip().endswith(("all", "body"))


@pytest.mark.parametrize("slug", ["missing", "..%2Findex", "..%5Cindex", "%2E%2E"])
def test_read_refuses_names_outside_the_folder(client, tmp_wiki, slug):
    _stage(tmp_wiki)
    (tmp_wiki / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
    assert client.get(f"/candidates/{slug}").status_code in (404, 405)


@pytest.fixture
def roles(tmp_wiki, home):
    config = tmp_wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    made = {r: {"Authorization": f"Bearer {store.create_key(r, keys.scopes_for_role(r), role=r).key}"}
            for r in ("viewer", "contributor")}
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as c:
        yield c, made, tmp_wiki


def test_a_contributor_reads_but_cannot_promote_or_discard(roles):
    client, made, wiki = roles
    path = _stage(wiki)
    who = made["contributor"]
    assert client.get("/candidates", headers=who).status_code == 200
    assert client.get("/candidates/generations", headers=who).status_code == 200
    for route in ("/candidates/generations/promote", "/candidates/generations/discard",
                  "/candidates/promote-all", "/candidates/discard-all"):
        assert client.post(route, headers=who).status_code == 403, route
    assert path.exists()


def test_a_viewer_gets_nothing(roles):
    client, made, wiki = roles
    _stage(wiki)
    for route in ("/candidates", "/candidates/generations"):
        assert client.get(route, headers=made["viewer"]).status_code == 403, route


def _events(client):
    rows = client.get("/audit/events?limit=50").json()["records"]
    return [(r["event"], r["actor"]) for r in rows if r["event"].startswith("candidate_")]


def test_promote_and_discard_name_the_actor(client, tmp_wiki):
    _stage(tmp_wiki, "keep")
    _stage(tmp_wiki, "drop")
    client.post("/candidates/keep/promote")
    client.post("/candidates/drop/discard")
    assert sorted(_events(client)) == [("candidate_discarded", "local:local"),
                                       ("candidate_promoted", "local:local")]


def test_bulk_routes_record_each_page(client, tmp_wiki):
    _stage(tmp_wiki, "a-page")
    _stage(tmp_wiki, "b-page")
    client.post("/candidates/promote-all")
    _stage(tmp_wiki, "c-page")
    client.post("/candidates/discard-all")
    assert sorted(e for e, _ in _events(client)) == [
        "candidate_discarded", "candidate_promoted", "candidate_promoted"]


def test_an_audit_failure_does_not_undo_or_fail_the_action(client, tmp_wiki, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr("synthadoc.storage.log.AuditDB.write_event", broken)
    _stage(tmp_wiki, "keep")
    assert client.post("/candidates/keep/promote").status_code == 200
    assert (tmp_wiki / "wiki" / "keep.md").exists()


def _index(wiki):
    (wiki / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
    return lambda: (wiki / "wiki" / "index.md").read_text(encoding="utf-8")


def test_promote_all_moves_every_page_before_anything_else_can_run(client, tmp_wiki, monkeypatch):
    """A decision made meanwhile by someone else must not break the batch halfway."""
    index = _index(tmp_wiki)
    _stage(tmp_wiki, "a-page")
    other = _stage(tmp_wiki, "b-page")

    async def decides_meanwhile(*_args, **_kwargs):
        other.unlink(missing_ok=True)
    monkeypatch.setattr("synthadoc.storage.log.AuditDB.write_event", decides_meanwhile)

    response = client.post("/candidates/promote-all")
    assert response.status_code == 200
    assert response.json()["promoted"] == ["a-page", "b-page"]
    assert "[[a-page]]" in index() and "[[b-page]]" in index()


@pytest.mark.parametrize("route,key", [("promote-all", "promoted"), ("discard-all", "discarded")])
def test_a_page_that_vanished_is_skipped_and_not_reported(client, tmp_wiki, monkeypatch, route, key):
    index = _index(tmp_wiki)
    _stage(tmp_wiki, "a-page")
    gone = _stage(tmp_wiki, "b-page")
    real_glob = type(gone).glob

    def listed_then_removed(self, pattern):
        found = list(real_glob(self, pattern))
        if self.name == "candidates":
            gone.unlink(missing_ok=True)          # handled elsewhere after the listing
        return iter(found)
    monkeypatch.setattr(type(gone), "glob", listed_then_removed)

    response = client.post(f"/candidates/{route}")
    assert response.status_code == 200
    assert response.json()[key] == ["a-page"]
    assert "b-page" not in index()
    monkeypatch.undo()
    assert [e for e, _ in _events(client)] == [f"candidate_{key}"]


def test_only_an_admin_sees_server_paths_in_sources(roles):
    client, made, wiki = roles
    outside = str(wiki.parent / "private-folder" / "notes.pdf")
    _stage(wiki, "leaky", f"---\ntitle: L\nsources:\n- file: '{outside}'\n---\nbody\n")
    shown = client.get("/candidates/leaky", headers=made["contributor"]).json()["sources"]
    assert shown and "private-folder" not in shown[0]


@pytest.mark.parametrize("front", ["just a line of text", "- a\n- list", "title: [never closed"])
def test_promote_accepts_a_page_whose_front_matter_is_malformed(client, tmp_wiki, front):
    """It can be read, so it can be decided on."""
    _stage(tmp_wiki, "odd-page", f"---\n{front}\n---\nBody.\n")
    assert client.get("/candidates/odd-page").status_code == 200
    assert client.post("/candidates/odd-page/promote").status_code == 200
    assert (tmp_wiki / "wiki" / "odd-page.md").is_file()


def test_a_page_decided_on_while_the_list_is_read_is_left_out(client, tmp_wiki, monkeypatch):
    """The list is read off the event loop, so a promotion can happen meanwhile."""
    _stage(tmp_wiki, "staying")
    _stage(tmp_wiki, "leaving")
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name == "leaving.md":
            raise FileNotFoundError(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    listed = client.get("/candidates")
    assert listed.status_code == 200
    assert [p["slug"] for p in listed.json()] == ["staying"]
