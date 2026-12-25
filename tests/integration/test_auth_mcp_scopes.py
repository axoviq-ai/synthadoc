# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Each MCP tool needs its scope, and an SSE session belongs to the key that opened it."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Mount

pytest.importorskip("mcp.server.fastmcp", reason="mcp>=1.0 (modelcontextprotocol) not installed")

from mcp import ClientSession  # noqa: E402
from mcp.client.sse import sse_client  # noqa: E402

from synthadoc.auth import keys, scope_map  # noqa: E402
from synthadoc.auth.authenticator import ApiKeyAuthenticator  # noqa: E402
from synthadoc.auth.middleware import AuthMiddleware  # noqa: E402
from synthadoc.auth.store import AuthStore  # noqa: E402
from synthadoc.core.queue import Job, JobStatus  # noqa: E402
from synthadoc.integration.mcp_server import create_mcp_server  # noqa: E402
from tests.integration.test_auth_streaming import KeyByMethod, serving  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    wiki = tmp_path / "wiki-root"
    wiki.mkdir()
    store = AuthStore.open(wiki)
    made = {r: store.create_key(r, keys.scopes_for_role(r), role=r).key
            for r in ("viewer", "operator", "admin")}
    orch = MagicMock()
    orch._root = wiki
    orch.lint = AsyncMock(return_value="job-1")
    orch.queue.list_jobs = AsyncMock(return_value=[Job(
        id="abc", operation="ingest", payload={"source": str(wiki / "raw_sources" / "a.txt")},
        status=JobStatus.FAILED, retries=0, error=f"cannot read {wiki / 'raw_sources' / 'a.txt'}")])
    return wiki, made, orch


def _app(wiki, mcp):
    app = Starlette(routes=[Mount("/mcp", app=mcp.sse_app())])
    app.add_middleware(AuthMiddleware, authenticator=ApiKeyAuthenticator(wiki), enforce=True)
    return app


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


async def _call(base, key, tool, args=None):
    async with sse_client(f"{base}/mcp/sse", headers=_bearer(key)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool, args or {})


def _text(result):
    return " ".join(c.text for c in result.content)


def test_every_tool_is_in_the_table_and_the_table_names_only_tools(env):
    mcp = create_mcp_server(env[2])
    tools = {t.name for t in mcp._tool_manager.list_tools()}
    assert tools == set(scope_map.TOOL_SCOPES)


async def test_a_tool_needs_its_scope(env):
    wiki, made, orch = env
    async with serving(_app(wiki, create_mcp_server(orch))) as base:
        refused = await _call(base, made["viewer"], "synthadoc_lint")
        assert refused.isError and "Not permitted" in _text(refused)
        orch.lint.assert_not_called()
        done = await _call(base, made["operator"], "synthadoc_lint")
        assert not done.isError, _text(done)
        orch.lint.assert_awaited()


async def test_a_tool_nobody_listed_is_refused_even_to_admin(env):
    wiki, made, orch = env
    mcp = create_mcp_server(orch)
    ran = []

    @mcp.tool()
    def synthadoc_brand_new() -> str:
        ran.append(True)
        return "ran"

    async with serving(_app(wiki, mcp)) as base:
        result = await _call(base, made["admin"], "synthadoc_brand_new")
    assert result.isError and ran == []


async def test_job_listing_hides_server_paths_from_non_admins(env):
    """The fixture's job has no submitter (a NULL-submitter row), so it's
    operator/admin-only under step 8's ownership rule (4.6) — use operator, not
    viewer, to keep testing path-hiding specifically rather than ownership."""
    wiki, made, orch = env
    async with serving(_app(wiki, create_mcp_server(orch))) as base:
        operator = _text(await _call(base, made["operator"], "synthadoc_jobs"))
        admin = _text(await _call(base, made["admin"], "synthadoc_jobs"))
    assert wiki.name not in operator and "raw_sources/a.txt" in operator
    assert wiki.name in admin


async def test_stdio_has_no_request_and_is_unrestricted(env):
    _wiki, _made, orch = env
    result = await create_mcp_server(orch).call_tool("synthadoc_lint", {})
    assert result is not None
    orch.lint.assert_awaited()


# ------------------------------------------------------------------ session binding

async def _open_stream(client, key):
    """Open an SSE stream and return (context, line iterator, path to post to). Keep the
    iterator alive: dropping it closes the stream."""
    context = client.stream("GET", "/mcp/sse", headers=_bearer(key))
    response = await context.__aenter__()
    lines = response.aiter_lines()
    while True:
        line = await asyncio.wait_for(lines.__anext__(), 5)
        if line.startswith("data: "):
            return context, lines, line[len("data: "):]


PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


async def test_only_the_key_that_opened_a_session_can_post_to_it(env):
    wiki, made, orch = env
    async with serving(_app(wiki, create_mcp_server(orch))) as base:
        async with httpx.AsyncClient(base_url=base, timeout=5) as client:
            context, lines, path = await _open_stream(client, made["viewer"])
            session_id = path.split("session_id=")[1]

            async def post(url, key):
                return (await client.post(url, json=PING, headers=_bearer(key))).status_code

            try:
                assert await post(path, made["viewer"]) == 202
                assert await post(path, made["admin"]) == 403
                # the same id written differently is still the viewer's session
                dashed = (f"{session_id[:8]}-{session_id[8:12]}-{session_id[12:16]}-"
                          f"{session_id[16:20]}-{session_id[20:]}").upper()
                assert await post(f"/mcp/messages/?session_id={dashed}", made["viewer"]) == 202
                assert await post(f"/mcp/messages/?session_id={dashed}", made["admin"]) == 403
                for bad in ("", "?session_id=nonsense", "?session_id=" + "0" * 32,
                            f"?session_id={'0' * 32}&session_id={session_id}",
                            f"?session_id={session_id}&session_id={'0' * 32}"):
                    assert await post("/mcp/messages/" + bad, made["viewer"]) == 403, bad
            finally:
                await lines.aclose()
                await context.__aexit__(None, None, None)
            # released when the stream closes
            for _ in range(50):
                if await post(path, made["viewer"]) == 403:
                    break
                await asyncio.sleep(0.1)
            assert await post(path, made["viewer"]) == 403


@pytest.mark.parametrize("chunks", [
    [b"event: endpoint\r\ndata: /mcp/messages/?session_id=", b"a" * 20, b"a" * 12 + b"\r\n",
     b"\r\n"],
    [b"event: endpoint\r\ndata: /mcp/messages/?x=1&session_id=" + b"a" * 32 + b"&y=2\r\n\r\n"],
], ids=["split-across-chunks", "extra-parameters"])
async def test_the_endpoint_event_is_read_however_it_arrives(chunks):
    from synthadoc.auth.principal import Principal

    me = Principal("k1", "api_key", "n", None, frozenset({"read"}), "w")
    seen = []

    class Auth:
        async def authenticate(self, credential, client_ip):
            return me

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        seen.append(dict(middleware._sessions))
        raise RuntimeError("stream broke")

    middleware = AuthMiddleware(inner, authenticator=Auth(), enforce=True,
                                authorize=lambda *_: True)
    scope = {"type": "http", "method": "GET", "path": "/mcp/sse", "query_string": b"",
             "headers": [(b"authorization", b"Bearer x")], "client": None}
    sent = []

    async def send(message):
        sent.append(message)

    with pytest.raises(RuntimeError):
        await middleware(scope, None, send)
    assert seen == [{"a" * 32: "k1"}]
    assert middleware._sessions == {}                       # removed even on error
    assert b"".join(m.get("body", b"") for m in sent) == b"".join(chunks)   # untouched


async def test_send_is_not_wrapped_with_enforcement_off():
    given = []

    async def inner(scope, receive, send):
        given.append(send)

    async def send(message):
        pass

    await AuthMiddleware(inner, authenticator=None, enforce=False)(
        {"type": "http", "method": "GET", "path": "/mcp/sse", "headers": []}, None, send)
    assert given == [send]


async def test_editing_a_live_page_over_mcp_needs_operate_not_just_write(env):
    """``synthadoc_write_page`` writes a page's text directly, without staging, which is what
    ``operate`` is for, so a contributor key is refused and an operator key is not."""
    wiki, made, orch = env
    contributor = AuthStore.open(wiki).create_key(
        "contrib", keys.scopes_for_role("contributor"), role="contributor").key
    orch.wiki_changed = AsyncMock()
    orch._search.sync_embeddings = AsyncMock()
    orch._audit.snapshot_if_changed = AsyncMock(return_value=False)
    args = {"slug": "alan-turing", "content": "rewritten"}
    async with serving(_app(wiki, create_mcp_server(orch))) as base:
        refused = await _call(base, contributor, "synthadoc_write_page", args)
        assert refused.isError and "Not permitted" in _text(refused)
        orch._store.write_page.assert_not_called()
        for role in ("operator", "admin"):
            done = await _call(base, made[role], "synthadoc_write_page", args)
            assert not done.isError, _text(done)
        assert orch._store.write_page.call_count == 2


async def test_a_contributor_can_still_ingest_over_mcp(env):
    wiki, _made, orch = env
    contributor = AuthStore.open(wiki).create_key(
        "contrib2", keys.scopes_for_role("contributor"), role="contributor").key
    orch.ingest = AsyncMock(return_value="job-9")
    async with serving(_app(wiki, create_mcp_server(orch))) as base:
        done = await _call(base, contributor, "synthadoc_ingest",
                           {"source": "https://example.com/doc"})
    assert not done.isError, _text(done)
    orch.ingest.assert_awaited_once()
