# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""The web page tells the browser what it may load, and every answer says how to read it.

The sign-in page holds a password field and a session. A script that ran inside it could read
both, so the page is served with a policy that allows scripts from its own files only.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synthadoc.integration import http_server
from synthadoc.integration.http_server import create_app

BASE = "http://127.0.0.1:7070"
REPO = Path(__file__).resolve().parents[2]
THEME_JS = '(function(){try{var t=localStorage.getItem("synthadoc-theme");}catch(e){}}());'


@pytest.fixture
def dist(tmp_path):
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        '<!doctype html><html><head><script src="/app/theme-init.js"></script>'
        '<script type="module" src="/app/assets/app.js"></script></head>'
        '<body><div id="root"></div></body></html>', encoding="utf-8")
    (root / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (root / "theme-init.js").write_text(THEME_JS, encoding="utf-8")
    (root / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside the dist folder", encoding="utf-8")
    return root


@pytest.fixture
def client(tmp_wiki, tmp_path_factory, monkeypatch, dist):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    monkeypatch.setattr(http_server, "_find_dist_dir", lambda: dist)
    with TestClient(create_app(wiki_root=tmp_wiki, bind_host="127.0.0.1"), base_url=BASE) as c:
        yield c


def _policy(response) -> dict[str, list[str]]:
    parsed: dict[str, list[str]] = {}
    for directive in response.headers["content-security-policy"].split(";"):
        name, *values = directive.split()
        parsed[name] = values
    return parsed


# ----------------------------------------------------------------- the page and its files

@pytest.mark.parametrize("path", ["/app/", "/app/chat/abc", "/app/assets/app.js",
                                  "/app/theme-init.js", "/app/favicon.svg"])
def test_every_page_and_file_under_app_carries_the_policy(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert "content-security-policy" in r.headers
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"
    assert "camera=()" in r.headers["permissions-policy"]


def test_the_redirect_to_the_page_carries_them_too(client):
    r = client.get("/app", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["x-content-type-options"] == "nosniff"


def test_the_policy_allows_scripts_from_the_page_s_own_files_only(client):
    policy = _policy(client.get("/app/"))
    assert policy["default-src"] == ["'none'"]
    assert policy["script-src"] == ["'self'"]                 # no inline, no eval, no other host
    assert policy["connect-src"] == ["'self'"]
    assert policy["object-src"] == ["'none'"]
    assert policy["base-uri"] == ["'none'"]
    assert policy["frame-ancestors"] == ["'none'"]
    assert policy["form-action"] == ["'self'"]


def test_the_policy_loads_no_image_from_another_host(client):
    # A remote image is a request the page makes for whoever wrote the markdown.
    images = _policy(client.get("/app/"))["img-src"]
    assert set(images) == {"'self'", "data:"}


def test_styles_stay_inline_only_because_the_editor_injects_style_elements(client):
    policy = _policy(client.get("/app/"))
    assert policy["style-src"] == ["'self'", "'unsafe-inline'"]
    assert "'unsafe-inline'" not in policy["script-src"]


# ----------------------------------------------------------------- the files themselves

def test_a_file_in_the_build_is_served_as_itself_not_as_the_page(client):
    js = client.get("/app/theme-init.js")
    assert js.text == THEME_JS
    assert "javascript" in js.headers["content-type"]
    svg = client.get("/app/favicon.svg")
    assert svg.headers["content-type"].startswith("image/svg+xml")


def test_an_unknown_path_still_gets_the_page(client):
    r = client.get("/app/some/client/route")
    assert r.status_code == 200 and '<div id="root">' in r.text


@pytest.mark.parametrize("path", ["/app/..%2fsecret.txt", "/app/%2e%2e/secret.txt",
                                  "/app/..%5csecret.txt", "/app/assets/../../secret.txt"])
def test_a_path_cannot_leave_the_build_folder(client, path):
    r = client.get(path)
    assert "outside the dist folder" not in r.text


# ----------------------------------------------------------------- everything else

def test_api_answers_are_not_sniffed_and_leak_no_referrer(client):
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "content-security-policy" not in r.headers      # a policy is for pages, not JSON


def test_a_refused_request_is_covered_too(client):
    r = client.get("/status", headers={"Origin": "https://evil.example",
                                       "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert r.headers["x-content-type-options"] == "nosniff"


def test_an_existing_header_is_not_overwritten(client, monkeypatch):
    # A route that sets its own Referrer-Policy keeps it.
    from synthadoc.security.headers import SecurityHeadersMiddleware
    sent: list = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"referrer-policy", b"same-origin")]})
        await send({"type": "http.response.body", "body": b""})

    async def run():
        async def receive():
            return {"type": "http.request"}

        async def send(message):
            sent.append(message)
        await SecurityHeadersMiddleware(app)({"type": "http", "path": "/x"}, receive, send)

    import asyncio
    asyncio.run(run())
    headers = [h for h in sent[0]["headers"] if h[0] == b"referrer-policy"]
    assert headers == [(b"referrer-policy", b"same-origin")]


# ----------------------------------------------------------------- what ships

def _tags(html: str, name: str) -> list[str]:
    return re.findall(rf"<{name}\b[^>]*>(?:.*?</{name}>)?", html, flags=re.S | re.I)


@pytest.mark.parametrize("index", [REPO / "web-ui" / "index.html",
                                   REPO / "synthadoc" / "data" / "web-ui" / "dist" / "index.html"],
                         ids=["source", "built"])
def test_the_page_has_no_inline_script_and_loads_only_its_own_files(index):
    html = index.read_text(encoding="utf-8")
    for tag in _tags(html, "script"):
        src = re.search(r'\bsrc="([^"]+)"', tag)
        assert src, f"inline script would be blocked by the policy: {tag[:80]}"
        assert not re.match(r"(?i)(https?:)?//", src.group(1)), f"script from another host: {src.group(1)}"
    for tag in _tags(html, "link"):
        href = re.search(r'\bhref="([^"]+)"', tag)
        if href:
            assert not re.match(r"(?i)(https?:)?//", href.group(1)), f"file from another host: {href.group(1)}"
    assert not re.search(r"\son\w+\s*=", html), "inline event handler"


def test_the_built_page_points_every_file_at_the_folder_it_is_served_from():
    built = (REPO / "synthadoc" / "data" / "web-ui" / "dist" / "index.html").read_text(encoding="utf-8")
    for url in re.findall(r'(?:src|href)="([^"]+)"', built):
        assert url.startswith("/app/"), url
