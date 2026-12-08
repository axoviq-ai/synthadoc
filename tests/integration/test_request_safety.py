# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Requests a browser makes for another website are refused, and names stay inside the wiki.

All of this applies with authentication off, which is the default.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from synthadoc.integration.http_server import create_app

BASE = "http://127.0.0.1:7070"
PAGE = "---\ntitle: T\nstatus: active\n---\nbody\n"


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


@pytest.fixture
def client(tmp_wiki, home):
    with TestClient(create_app(wiki_root=tmp_wiki, bind_host="127.0.0.1"),
                    base_url=BASE) as c:
        yield c


# ---------------------------------------------------------------- other websites

@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    {"Origin": "https://evil.example"},
    {"Origin": "http://127.0.0.1:7396", "Sec-Fetch-Site": "same-site"},
    {"Origin": "http://192.168.1.20", "Sec-Fetch-Site": "cross-site"},
    {"Origin": "null", "Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "cross-site"},                      # <img src=...> sends no Origin
    {"Sec-Fetch-Site": "same-site"},
], ids=["public", "origin-only", "other-port", "lan", "null", "image-tag", "same-site"])
@pytest.mark.parametrize("method,path", [
    ("GET", "/query?q=run+lint"), ("GET", "/query/stream?q=run+lint"),
    ("POST", "/jobs/cancel-pending"), ("POST", "/candidates/discard-all"),
    ("POST", "/shutdown"), ("GET", "/status"), ("GET", "/mcp/sse"), ("GET", "/"),
])
def test_another_website_is_refused(client, headers, method, path):
    response = client.request(method, path, headers=headers)
    assert response.status_code == 403, f"{method} {path} {headers}"


@pytest.mark.parametrize("headers", [
    {},                                                     # CLI, MCP clients, other wikis
    {"Sec-Fetch-Site": "none"},                             # typed into the address bar
    {"Sec-Fetch-Site": "same-origin"},
    {"Origin": BASE, "Sec-Fetch-Site": "same-origin"},      # the web console
    {"Origin": "app://obsidian.md", "Sec-Fetch-Site": "cross-site"},
    {"Origin": "app://obsidian.md"},
    {"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-site"},  # web UI dev server
], ids=["no-browser", "typed", "same-origin", "console", "obsidian", "obsidian-2", "dev"])
def test_our_own_clients_are_not(client, headers):
    assert client.get("/status", headers=headers).status_code == 200
    assert client.post("/jobs/cancel-pending", headers=headers).status_code == 200


@pytest.mark.parametrize("path", ["/health", "/app", "/app/"])
def test_the_console_and_health_can_be_opened_from_anywhere(client, path):
    response = client.get(path, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code != 403


def test_a_preflight_from_another_website_gets_no_permission(client):
    response = client.options("/shutdown", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in response.headers


# ---------------------------------------------------------------- host names

@pytest.mark.parametrize("host", ["127.0.0.1:7070", "localhost:7070", "[::1]:7070",
                                  "LOCALHOST", "127.0.0.1"])
def test_loopback_names_are_served(client, host):
    assert client.get("/status", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example:7070", "127.0.0.1.evil.example",
                                  "localhost.evil.example:7070", "10.0.0.5:7070"])
def test_other_names_are_refused_on_a_loopback_server(client, host):
    """A website whose name resolves to this machine would otherwise be "same origin"."""
    headers = {"Host": host, "Origin": f"http://{host}", "Sec-Fetch-Site": "same-origin"}
    assert client.get("/status", headers=headers).status_code == 403
    assert client.get("/status", headers={"Host": host}).status_code == 403


@pytest.mark.parametrize("bind", ["0.0.0.0", None])
def test_a_shared_server_accepts_any_name(tmp_wiki, home, bind):
    """Someone who binds to the network is reached by names we cannot know."""
    with TestClient(create_app(wiki_root=tmp_wiki, bind_host=bind), base_url=BASE) as c:
        assert c.get("/status", headers={"Host": "wiki.office.lan:7070"}).status_code == 200
        assert c.get("/status", headers={"Origin": "https://evil.example"}).status_code == 403


def test_serve_tells_the_app_where_it_is_bound():
    import inspect

    from synthadoc.cli import serve

    assert "bind_host=cfg.server.host" in inspect.getsource(serve.serve_cmd)


# ---------------------------------------------------------------- behind a reverse proxy

def _proxied(tmp_wiki, bind):
    config = tmp_wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + '\n[server]\nallowed_hosts = ["Wiki.Example.com"]\n')
    return TestClient(create_app(wiki_root=tmp_wiki, bind_host=bind), base_url=BASE)


@pytest.mark.parametrize("bind", ["127.0.0.1", "0.0.0.0"])
@pytest.mark.parametrize("host", ["127.0.0.1:7070", "wiki.example.com"],
                         ids=["proxy-rewrites-host", "proxy-keeps-host"])
def test_a_configured_name_works_through_a_proxy(tmp_wiki, home, bind, host):
    headers = {"Host": host, "Origin": "https://wiki.example.com", "Sec-Fetch-Site": "same-origin"}
    with _proxied(tmp_wiki, bind) as c:
        assert c.get("/status", headers=headers).status_code == 200
        assert c.post("/jobs/cancel-pending", headers=headers).status_code == 200


def test_a_configured_name_trusts_nothing_else(tmp_wiki, home):
    with _proxied(tmp_wiki, "127.0.0.1") as c:
        for origin in ("https://wiki.example.com.evil.example", "https://evil.example",
                       "ftp://wiki.example.com"):
            assert c.get("/status", headers={"Origin": origin}).status_code == 403, origin
        assert c.get("/status", headers={"Host": "other.example.com"}).status_code == 403


# ---------------------------------------------------------------- names stay inside

BAD = ["..%5C..%5C..%5Cvictim", "..%5Cvictim", "sub%5Cpage", "%2E%2E", "C%3Avictim"]


@pytest.fixture
def victim(tmp_wiki):
    target = tmp_wiki.parent / "victim.md"
    target.write_text(PAGE)
    yield target
    target.unlink(missing_ok=True)


@pytest.mark.parametrize("slug", BAD)
@pytest.mark.parametrize("action", ["promote", "discard"])
def test_a_staged_page_name_cannot_leave_the_folder(client, victim, tmp_wiki, slug, action):
    (tmp_wiki / "wiki" / "candidates").mkdir(parents=True, exist_ok=True)
    response = client.post(f"/candidates/{slug}/{action}")
    assert response.status_code == 404, response.text
    assert victim.read_text() == PAGE
    assert not (tmp_wiki / "wiki" / "victim.md").exists()


@pytest.mark.parametrize("slug", ["../../victim", r"..\..\victim", "C:victim", ".."])
def test_a_transition_does_not_look_outside_the_wiki(client, victim, slug):
    response = client.post("/lifecycle/transition",
                           json={"slug": slug, "to_state": "archived", "reason": "x"})
    assert response.status_code == 404, response.text
    assert victim.read_text() == PAGE


def test_ordinary_staged_pages_still_work(client, tmp_wiki, monkeypatch):
    # promoting starts an overview and link pass in the background, which need an LLM
    from synthadoc.core.orchestrator import Orchestrator
    monkeypatch.setattr(Orchestrator, "link_promoted_pages", AsyncMock())
    monkeypatch.setattr(Orchestrator, "refresh_overview", AsyncMock())
    staged = tmp_wiki / "wiki" / "candidates"
    staged.mkdir(parents=True, exist_ok=True)
    (staged / "alan-turing.md").write_text(PAGE)
    (staged / "café notes.md").write_text(PAGE, encoding="utf-8")
    assert client.post("/candidates/alan-turing/promote").status_code == 200
    assert (tmp_wiki / "wiki" / "alan-turing.md").exists()
    assert client.post("/candidates/caf%C3%A9%20notes/discard").status_code == 200


# ---------------------------------------------------------------- wiki to wiki

async def test_cross_wiki_calls_between_real_servers_still_work(tmp_path, home):
    """A server calling a server sends no browser headers, so the guard lets it through."""
    from synthadoc.agents.cross_wiki_query_agent import CrossWikiQueryAgent
    from synthadoc.integration.http_server import _cw_fetch_peer_epochs
    from tests.integration.test_auth_streaming import serving

    peer = tmp_path / "peer-wiki"
    for folder in ("wiki", ".synthadoc/logs"):
        (peer / folder).mkdir(parents=True)
    (peer / ".synthadoc" / "config.toml").write_text(
        '[agents]\ndefault = { provider = "ollama", model = "m" }\n')
    (peer / "wiki" / "zebra.md").write_text(
        "---\ntitle: Zebra\nstatus: active\n---\n# Zebra\n\nZebra facts about stripes.\n")
    app = create_app(wiki_root=peer, bind_host="127.0.0.1")
    async with app.router.lifespan_context(app):
        async with serving(_without_lifespan(app)) as base:
            port = int(base.rsplit(":", 1)[1])
            registry = {"peer-wiki": {"port": port, "path": str(peer)}}
            epochs = await _cw_fetch_peer_epochs(registry, "me", 0)
            assert epochs["peer-wiki"] >= 0, "the peer's /epoch was refused"
            agent = CrossWikiQueryAgent.__new__(CrossWikiQueryAgent)
            agent._http_timeout = 10
            found = await agent._fetch_retrieve(base, "zebra stripes", ["zebra stripes"])
            assert [p["slug"] for p in found.pages] == ["zebra"]


def _without_lifespan(app):
    async def wrapped(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                await send({"type": message["type"] + ".complete"})
                if message["type"] == "lifespan.shutdown":
                    return
        await app(scope, receive, send)
    return wrapped
