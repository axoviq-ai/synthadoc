# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A streaming command (query, cross-wiki query) that the server refuses says so in words.

The refusal arrives as the start of a streamed response whose body has not been read. The CLI
used to read that body while building its message and print a raw httpx error instead.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import typer
from unittest.mock import patch

import synthadoc.cli._http as _http_module
from synthadoc.cli._credentials import Target


class _Refuse(BaseHTTPRequestHandler):
    status = 403
    detail = "Not permitted"

    def do_GET(self):
        body = json.dumps({"detail": self.detail}).encode()
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def refusing_server():
    server = HTTPServer(("127.0.0.1", 0), _Refuse)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(5)


def _run(url, kind, capsys):
    from synthadoc.config import Config, AgentsConfig, AgentConfig
    cfg = Config(agents=AgentsConfig(default=AgentConfig(provider="gemini", model="x")))
    target = Target(url, {"Authorization": "Bearer sd_test"}, kind, True)
    with patch.object(_http_module, "_call_target", return_value=(target, cfg)):
        with pytest.raises((typer.Exit, SystemExit)):
            list(_http_module.get_stream("w", "/query/stream", q="x"))
    return capsys.readouterr()


def test_a_key_without_the_scope_gets_the_key_message(refusing_server, capsys):
    out = _run(refusing_server, "env", capsys)
    text = out.out + out.err
    assert "refused the key in SYNTHADOC_API_KEY (403)" in text
    assert "ResponseNotRead" not in text and "stream interrupted" not in text


def test_a_refused_admin_key_gets_the_admin_key_message(refusing_server, capsys):
    _Refuse.detail = "Not permitted"
    out = _run(refusing_server, "admin", capsys)
    text = out.out + out.err
    # the admin key holds every scope, so a 403 is the server's own message, still readable
    assert "ResponseNotRead" not in text
    assert "Server returned 403" in text
