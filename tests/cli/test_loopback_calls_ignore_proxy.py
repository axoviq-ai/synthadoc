# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A call to a wiki on this machine never goes through an HTTP proxy: it carries a key."""
from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from synthadoc.agents.cross_wiki_query_agent import CrossWikiQueryAgent
from synthadoc.cli import _http
from synthadoc.cli._credentials import Target
from synthadoc.integration.http_server import _cw_fetch_peer_epochs

HEADERS = {"Authorization": "Bearer FAKE"}


def _server(seen: list):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            seen.append(self.headers.get("Authorization"))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = b'{"epoch": 1, "wiki_name": "w", "pages": [], "purpose_summary": ""}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_DELETE = _reply

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def net(monkeypatch):
    """A wiki server and a proxy, with the environment pointing every request at the proxy."""
    at_wiki, at_proxy = [], []
    wiki, proxy = _server(at_wiki), _server(at_proxy)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_port}")
    yield wiki.server_port, at_wiki, at_proxy
    wiki.shutdown()
    proxy.shutdown()


def _agent():
    return CrossWikiQueryAgent(provider=None, registry={}, own_wiki_name="me")


@pytest.mark.parametrize("call", [
    lambda: _http.get("w", "/status"),
    lambda: _http.post("w", "/jobs/lint", {}),
    lambda: _http.delete("w", "/jobs/1"),
    lambda: list(_http.get_stream("w", "/query/stream")),
], ids=["get", "post", "delete", "stream"])
def test_cli_helpers_go_straight_to_the_server(net, call):
    port, at_wiki, at_proxy = net
    target = Target(f"http://127.0.0.1:{port}", dict(HEADERS), "admin")
    cfg = type("Cfg", (), {"server": type("S", (), {
        "client_timeout_seconds": 5, "client_llm_timeout_seconds": 5,
        "client_stream_timeout_seconds": 5})()})()
    with patch.object(_http, "_call_target", return_value=(target, cfg)):
        call()
    assert at_proxy == [] and at_wiki == ["Bearer FAKE"]


def test_peer_retrieval_and_epochs_go_straight_to_a_loopback_peer(net):
    port, at_wiki, at_proxy = net

    async def run():
        await _agent()._fetch_retrieve(f"http://127.0.0.1:{port}", "q", [], dict(HEADERS))
        await _cw_fetch_peer_epochs({"peer": {"port": port}}, "me", 0, headers={"peer": HEADERS})

    asyncio.run(run())
    assert at_proxy == [] and at_wiki == ["Bearer FAKE", "Bearer FAKE"]


def test_status_all_goes_straight_to_the_server(net, tmp_path):
    from synthadoc.cli.status import render_status_all
    port, at_wiki, at_proxy = net
    render_status_all({"w": {"port": port, "path": str(tmp_path)}})
    assert at_proxy == [] and len(at_wiki) == 3          # probe, scheme check (config unreadable here), /status


def test_export_goes_straight_to_the_server(net):
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    port, at_wiki, at_proxy = net
    with patch("synthadoc.cli.export.resolve_wiki", return_value="w"), \
            patch("synthadoc.cli.export.call_target",
                  return_value=(f"http://127.0.0.1:{port}", dict(HEADERS), "admin", True)):
        CliRunner().invoke(app, ["export", "--format", "json", "-w", "w"])
    assert at_proxy == [] and at_wiki == ["Bearer FAKE"]
