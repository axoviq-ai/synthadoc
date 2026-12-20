# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Every route needs a scope; whatever is not listed is refused."""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from synthadoc.auth import keys, scope_map
from synthadoc.auth.middleware import is_public
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
ROLES = ("viewer", "contributor", "operator", "admin")


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


@pytest.fixture
def enforced(tmp_wiki, home):
    config = tmp_wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    made = {r: store.create_key(r, keys.scopes_for_role(r), role=r).key for r in ROLES}
    return tmp_wiki, made, store


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


def _app_routes(app):
    """(method, template) for every route that is not public, mounts excluded."""
    found = set()
    for route in app.routes:
        if isinstance(route, Mount):
            continue
        for method in route.methods or ():
            if method != "HEAD" and not is_public(method, route.path):
                found.add((method, route.path))
    return found


def test_the_table_matches_the_app_both_ways(enforced):
    app = create_app(wiki_root=enforced[0])
    real, listed = _app_routes(app), set(scope_map.ROUTE_SCOPES)
    assert real - listed == set(), "routes with no scope are refused to everyone: list them"
    assert listed - real == set(), "the table names routes that do not exist"
    assert set(scope_map.ROUTE_SCOPES.values()) <= set(keys.SCOPES)
    mounts = {r.path for r in app.routes if isinstance(r, Mount)}
    assert all(any(path.startswith(m + "/") for m in mounts)
               for _, path in scope_map.MOUNT_SCOPES)


def _expected(table_scope, role):
    return table_scope in keys.scopes_for_role(role)


@pytest.mark.parametrize("role", ROLES)
def test_each_role_is_refused_exactly_where_it_lacks_the_scope(enforced, role):
    """The handler is not run: authorization is asked directly, as the middleware asks it."""
    app = create_app(wiki_root=enforced[0])
    principal = _principal(role)
    for (method, template), needed in scope_map.ROUTE_SCOPES.items():
        path = re.sub(r"\{[^}]+\}", "x", template)
        scope = {"type": "http", "method": method, "path": path, "root_path": "", "app": app}
        assert scope_map.is_allowed(scope, principal) is _expected(needed, role), (
            f"{role} {method} {template} needs {needed}")


def _principal(role, scopes=None):
    from synthadoc.auth.principal import Principal
    return Principal("a" * 12, "api_key", role, role,
                     frozenset(scopes or keys.scopes_for_role(role)), "w")


def test_the_decided_rows(enforced):
    table = scope_map.ROUTE_SCOPES
    assert table[("GET", "/candidates")] == table[("GET", "/candidates/{slug}")] == "write"
    assert table[("GET", "/pages/{slug}/history")] == "operate"
    # the model's "reason" can quote a claim, and stale entries are still returned
    assert table[("GET", "/audit/citations/faithfulness/cache")] == "operate"
    assert table[("POST", "/candidates/{slug}/promote")] == "operate"
    assert table[("GET", "/docs")] == table[("GET", "/openapi.json")] == "admin"
    assert table[("POST", "/shutdown")] == "admin"
    assert table[("POST", "/query")] == "read"
    assert table[("POST", "/jobs/ingest")] == "write"


def test_a_scope_does_not_imply_another(enforced):
    app = create_app(wiki_root=enforced[0])
    scope = {"type": "http", "method": "GET", "path": "/jobs", "root_path": "", "app": app}
    assert scope_map.is_allowed(scope, _principal("ci", {"write"})) is False


def test_over_http(enforced):
    wiki, made, _ = enforced
    with TestClient(create_app(wiki_root=wiki), base_url=BASE) as client:
        viewer, admin = _bearer(made["viewer"]), _bearer(made["admin"])
        assert client.get("/status", headers=viewer).status_code == 200
        for method, path in [("POST", "/shutdown"), ("GET", "/registry"), ("DELETE", "/jobs"),
                             ("POST", "/jobs/lint"), ("POST", "/jobs/ingest"),
                             ("GET", "/candidates"), ("GET", "/openapi.json")]:
            response = client.request(method, path, headers=viewer)
            assert response.status_code == 403, f"{method} {path}"
            assert response.json() == {"detail": "Not permitted"}
        assert client.get("/openapi.json", headers=admin).status_code == 200
        assert client.get("/candidates", headers=_bearer(made["operator"])).status_code == 200
        # unknown path, wrong method, slash redirect: refused, even to an admin
        for method, path in [("GET", "/nope"), ("PUT", "/status"), ("GET", "/status/"),
                             ("GET", "/mcp/other"), ("GET", "/mcp")]:
            assert client.request(method, path, headers=admin).status_code == 403, path
        assert client.get("/nope").status_code == 401


def test_a_route_nobody_listed_is_refused(enforced):
    wiki, made, _ = enforced
    app = create_app(wiki_root=wiki, enable_mcp=False)

    @app.get("/brand-new")
    async def brand_new():
        return {"ran": True}

    # after the SPA catch-all, which does not match this path
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/brand-new", headers=_bearer(made["admin"])).status_code == 403


def test_status_gives_the_folder_path_only_to_admin(enforced):
    wiki, made, _ = enforced
    with TestClient(create_app(wiki_root=wiki), base_url=BASE) as client:
        viewer = client.get("/status", headers=_bearer(made["viewer"])).json()
        admin = client.get("/status", headers=_bearer(made["admin"])).json()
    assert admin["wiki"] == str(wiki)
    assert viewer["wiki"] == wiki.name


def test_job_listings_hide_server_paths_from_non_admins(enforced):
    """Server paths stay hidden from a non-admin even reading their own job (step 8
    adds ownership on top of this, it doesn't replace it) — and a different,
    non-operator principal must not see the job at all (step 8, 4.6)."""
    wiki, made, _ = enforced
    (wiki / "raw_sources" / "a.txt").write_text("text")
    with TestClient(create_app(wiki_root=wiki), base_url=BASE) as client:
        created = client.post("/jobs/ingest", json={"source": "raw_sources/a.txt"},
                              headers=_bearer(made["contributor"]))
        assert created.status_code == 200
        job_id = created.json()["job_id"]
        own_listing = client.get("/jobs", headers=_bearer(made["contributor"])).text
        own = client.get(f"/jobs/{job_id}", headers=_bearer(made["contributor"])).json()
        foreign = client.get(f"/jobs/{job_id}", headers=_bearer(made["viewer"]))
        admin = client.get(f"/jobs/{job_id}", headers=_bearer(made["admin"])).json()
    assert str(wiki) not in own_listing and str(wiki).replace("\\", "\\\\") not in own_listing
    assert own["payload"]["source"] == "raw_sources/a.txt"
    assert foreign.status_code == 404, "a non-owner, non-operator must not see someone else's job"
    assert admin["payload"]["source"].endswith("a.txt") and str(wiki.name) in admin["payload"]["source"]


def test_enforce_off_still_shows_paths_and_runs_everything(tmp_wiki, home):
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as client:
        assert client.get("/status").json()["wiki"] == str(tmp_wiki)
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/candidates").status_code == 200


def test_without_the_apps_routes_everything_is_refused():
    """Middleware wrapped outside the app cannot know the route, so it must not guess."""
    scope = {"type": "http", "method": "GET", "path": "/status", "root_path": ""}
    assert scope_map.is_allowed(scope, _principal("admin")) is False


def test_a_viewer_cannot_read_old_page_text_through_history(enforced):
    """Snapshots keep what a page used to say, including what retract has since removed."""
    import asyncio

    from synthadoc.storage.log import AuditDB

    wiki, made, _ = enforced

    async def seed():
        db = AuditDB(wiki / ".synthadoc" / "audit.db")
        await db.init()
        await db.record_lifecycle_event("p", "draft", "active", "lint", "lint",
                                        content_snapshot="# P\n\nremoved@example.com", force=True)

    asyncio.run(seed())
    url = "/pages/p/history?index=1&include_content=true"
    with TestClient(create_app(wiki_root=wiki), base_url=BASE) as client:
        for role in ("viewer", "contributor"):
            assert client.get(url, headers=_bearer(made[role])).status_code == 403
        seen = client.get(url, headers=_bearer(made["operator"]))
        assert seen.status_code == 200 and "removed@example.com" in seen.text
        # the listings carry no page text, so they stay readable
        for listing in ("/snapshots", "/lifecycle/events"):
            response = client.get(listing, headers=_bearer(made["viewer"]))
            assert response.status_code == 200 and "removed@example.com" not in response.text


def test_citation_excerpts_need_operate(enforced):
    """The excerpt is stored page text: it survives a later edit or retract of the page."""
    import asyncio

    from synthadoc.storage.log import AuditDB

    wiki, made, _ = enforced

    async def seed():
        db = AuditDB(wiki / ".synthadoc" / "audit.db")
        await db.init()
        await db.record_claim_citations("p", [{
            "source_file": "a.txt", "line_start": 3, "line_end": 4,
            "claim_excerpt": "Contact removed@example.com"}])

    asyncio.run(seed())
    with TestClient(create_app(wiki_root=wiki), base_url=BASE) as client:
        for role in ("viewer", "contributor"):
            response = client.get("/provenance/citations", headers=_bearer(made[role]))
            assert response.status_code == 200
            assert "removed@example.com" not in response.text
            row = response.json()["citations"][0]           # which source and lines, still
            assert (row["source_file"], row["line_start"], row["line_end"]) == ("a.txt", 3, 4)
            assert row["claim_excerpt"] == "" and response.json()["total"] == 1
        seen = client.get("/provenance/citations", headers=_bearer(made["operator"]))
        assert seen.json()["citations"][0]["claim_excerpt"] == "Contact removed@example.com"


def test_citation_excerpts_are_unchanged_with_enforcement_off(tmp_wiki, home):
    import asyncio

    from synthadoc.storage.log import AuditDB

    async def seed():
        db = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
        await db.init()
        await db.record_claim_citations("p", [{
            "source_file": "a.txt", "line_start": 1, "line_end": 1, "claim_excerpt": "text"}])

    asyncio.run(seed())
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as client:
        assert client.get("/provenance/citations").json()["citations"][0]["claim_excerpt"] == "text"


def test_status_shows_a_non_admin_the_display_name_not_the_mount_name(enforced, monkeypatch):
    """In Docker every wiki is mounted at /wiki; the name Peter chose is what a reader should see."""
    wiki, made, _ = enforced
    monkeypatch.delenv("SYNTHADOC_WIKI_NAME", raising=False)
    config = wiki / ".synthadoc" / "config.toml"
    config.write_text(config.read_text() + '\n[wiki]\ndisplay_name = "History of Computing"\n')
    with TestClient(create_app(wiki_root=wiki), base_url=BASE) as client:
        viewer = client.get("/status", headers=_bearer(made["viewer"])).json()
        admin = client.get("/status", headers=_bearer(made["admin"])).json()
    assert viewer["wiki"] == "History of Computing"
    assert admin["wiki"] == str(wiki)                 # admin tools still get the folder
