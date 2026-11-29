# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""MCP over SSE and streamed responses behind the middleware, over a real socket.

Step 3 gives each MCP tool a scope, and depends on what ``test_tool_sees_the_senders_key``
pins: ``mcp`` runs a tool in the task of the long-lived SSE connection, so only the
message's own request says who **sent** the call. ``pyproject.toml`` allows any ``mcp`` 1.x.
"""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Mount, Route

pytest.importorskip("mcp.server.fastmcp", reason="mcp>=1.0 (modelcontextprotocol) not installed")

from mcp import ClientSession  # noqa: E402
from mcp.client.sse import sse_client  # noqa: E402
from mcp.server.fastmcp import Context, FastMCP  # noqa: E402

from synthadoc.auth.authenticator import ApiKeyAuthenticator  # noqa: E402
from synthadoc.auth.middleware import AuthMiddleware  # noqa: E402
from synthadoc.auth.principal import principal_of  # noqa: E402
from synthadoc.auth.store import AuthStore  # noqa: E402


@pytest.fixture
def keys_(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    store = AuthStore.open(wiki)
    return wiki, store.create_key("alice", ("read",)).key, store.create_key("bob", ("read",)).key


def _reset_sse_exit_flag():
    """``sse-starlette`` keeps a process-wide "exiting" flag that a stopping server can set,
    which would cut off every later SSE stream in this test process."""
    with contextlib.suppress(ImportError):
        from sse_starlette.sse import AppStatus
        AppStatus.should_exit = False


@asynccontextmanager
async def serving(app):
    _reset_sse_exit_flag()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning",
                                           timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            assert not task.done(), "server did not start"
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(task, 10)
        _reset_sse_exit_flag()


def guarded(app, wiki):
    # Added to the app, as create_app does: the scope check reads the app's own routes.
    app.add_middleware(AuthMiddleware, authenticator=ApiKeyAuthenticator(wiki), enforce=True)
    return app


def probe_app(wiki):
    mcp = FastMCP("probe")

    @mcp.tool()
    def whoami(ctx: Context) -> str:
        request = ctx.request_context.request
        return f"{request.method} {principal_of(request.scope).name}"

    return guarded(Starlette(routes=[Mount("/mcp", app=mcp.sse_app())]), wiki)


class KeyByMethod(httpx.Auth):
    """One key opens the stream, another sends the messages."""

    def __init__(self, get_key: str, post_key: str) -> None:
        self.keys = {"GET": get_key, "POST": post_key}

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.keys[request.method]}"
        yield request


async def test_a_tool_reads_the_messages_own_request(keys_):
    """Not the GET that opened the stream: that is whose rights a tool check must use."""
    wiki, alice, _ = keys_
    async with serving(probe_app(wiki)) as base:
        async with sse_client(f"{base}/mcp/sse",
                              headers={"Authorization": f"Bearer {alice}"}) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("whoami", {})
    assert [c.text for c in result.content] == ["POST alice"]


async def test_another_key_cannot_send_into_a_session(keys_):
    wiki, alice, bob = keys_
    async with serving(probe_app(wiki)) as base:
        with pytest.raises(BaseException):
            async with asyncio.timeout(10):
                async with sse_client(f"{base}/mcp/sse",
                                      auth=KeyByMethod(alice, bob)) as (read, write):
                    async with ClientSession(read, write) as session:
                        await asyncio.wait_for(session.initialize(), 3)


async def test_mcp_refuses_both_halves_without_a_key(keys_):
    wiki, _, _ = keys_
    async with serving(probe_app(wiki)) as base:
        async with httpx.AsyncClient(base_url=base, timeout=5) as client:
            assert (await client.get("/mcp/sse")).status_code == 401
            posted = await client.post("/mcp/messages/?session_id=" + "0" * 32, json={})
            assert posted.status_code == 401


async def test_streaming_is_not_buffered_and_disconnects(keys_):
    wiki, alice, _ = keys_
    release, closed = asyncio.Event(), asyncio.Event()

    async def chunks():
        try:
            yield b"first\n"
            await release.wait()                    # never set: the client leaves first
            yield b"second\n"
        finally:
            closed.set()

    async def stream(_request):
        return StreamingResponse(chunks(), media_type="text/event-stream")

    app = guarded(Starlette(routes=[Route("/query/stream", stream)]), wiki)
    async with serving(app) as base:
        async with httpx.AsyncClient(base_url=base, timeout=5) as client:
            headers = {"Authorization": f"Bearer {alice}"}
            async with client.stream("GET", "/query/stream", headers=headers) as response:
                assert response.status_code == 200
                first = await asyncio.wait_for(response.aiter_lines().__anext__(), 3)
                assert first == "first"
        await asyncio.wait_for(closed.wait(), 5)
