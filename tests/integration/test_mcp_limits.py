# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``/mcp`` has a body size cap and the same Host rule as the rest of the server."""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from synthadoc.integration.http_server import ContentSizeLimitMiddleware, create_app

pytest.importorskip("mcp.server.fastmcp", reason="mcp>=1.0 (modelcontextprotocol) not installed")

POST = "/mcp/messages/?session_id=0123456789abcdef0123456789abcdef"
JSON = {"Content-Type": "application/json"}      # FastMCP checks this before the Host


def _call(scope, chunks, *, content_length=None):
    """Run the middleware once; returns (status of the response it sent or None, body bytes the app saw)."""
    seen, status = [], []
    headers = [(b"content-length", str(content_length).encode())] if content_length is not None else []
    scope = {"type": "http", "headers": headers, **scope}
    queue = list(chunks)

    async def receive():
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])

    async def app(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            seen.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 202, "headers": []})

    asyncio.run(ContentSizeLimitMiddleware(app, max_bytes=100)(scope, receive, send))
    return (status[0] if status else None), b"".join(seen)


def _post(chunks, content_length=None):
    return _call({"path": "/mcp/messages/", "method": "POST"}, chunks, content_length=content_length)


def test_an_oversized_mcp_post_is_413_by_content_length_before_the_app_reads_it():
    status, seen = _post([{"type": "http.request", "body": b"x" * 500}], content_length=500)
    assert status == 413 and seen == b""


def test_an_oversized_chunked_mcp_post_is_413_without_a_content_length():
    chunks = [{"type": "http.request", "body": b"x" * 60, "more_body": True},
              {"type": "http.request", "body": b"x" * 60, "more_body": False}]
    status, seen = _post(chunks)
    assert status == 413 and seen == b""


def test_a_normal_mcp_post_reaches_the_app():
    status, seen = _post([{"type": "http.request", "body": b"x" * 50}], content_length=50)
    assert status == 202 and seen == b"x" * 50


def test_an_mcp_get_stream_is_not_counted_or_buffered():
    status, seen = _call({"path": "/mcp/sse", "method": "GET"}, [], content_length=None)
    assert status == 202                                   # passed straight through


def test_other_paths_are_still_capped():
    status, _ = _call({"path": "/ingest", "method": "POST"},
                      [{"type": "http.request", "body": b"x" * 500}], content_length=500)
    assert status == 413


# ---------------------------------------------------------------- the Host rule

def _client(wiki, bind_host, host):
    return TestClient(create_app(wiki_root=wiki, bind_host=bind_host), base_url=f"http://{host}",
                      client=("127.0.0.1", 50000))


def test_a_lan_host_name_reaches_mcp_behind_a_wide_bind(tmp_wiki):
    with _client(tmp_wiki, "0.0.0.0", "192.168.1.9:7070") as client:
        response = client.post(POST, content=b"{}", headers=JSON)
    assert response.status_code != 421                      # FastMCP's own host check is off


def test_an_unknown_host_is_refused_by_the_one_guard_on_a_loopback_bind(tmp_wiki):
    with _client(tmp_wiki, "127.0.0.1", "evil.example:7070") as client:
        response = client.post(POST, content=b"{}", headers=JSON)
    assert response.status_code in (403, 421)


def test_a_configured_name_is_accepted_on_a_loopback_bind(tmp_wiki):
    config = tmp_wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + '\n[server]\nallowed_hosts = ["wiki.example.com"]\n')
    with _client(tmp_wiki, "127.0.0.1", "wiki.example.com") as client:
        response = client.post(POST, content=b"{}", headers=JSON)
    assert response.status_code not in (403, 421)
