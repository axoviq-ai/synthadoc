# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``serve`` with ``[server] tls_cert`` / ``tls_key``: the listener, the refusals, the notices."""
from __future__ import annotations

import socket
import ssl
from unittest.mock import MagicMock, patch

import httpx
import pytest
import typer
from fastapi import FastAPI
from fastapi.testclient import TestClient

from synthadoc.auth.store import AuthStore
from synthadoc.cli.serve import _auth_startup_notice, _make_listeners
from synthadoc.config import AgentConfig, AgentsConfig, AuthConfig, Config, ServerConfig
from synthadoc.integration.http_server import create_app
from tests.security.tls_fixtures import tls11_hello_answer, make_tls_pair, serve_in_thread

GOOD = "correct horse battery staple"


def _cfg(cert="", key="", *, enforce=True, host="127.0.0.1", admin_host="127.0.0.1", allow=False):
    return Config(agents=AgentsConfig(default=AgentConfig(provider="gemini", model="m")),
                  server=ServerConfig(host=host, admin_host=admin_host, allow_plain_http=allow,
                                      tls_cert=str(cert), tls_key=str(key)),
                  auth=AuthConfig(enforce=enforce))


def _stub_app():
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}
    return app


@pytest.fixture
def pair(tmp_path):
    return make_tls_pair(tmp_path / "tls")


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))


def test_the_public_listener_gets_the_files_and_the_admin_one_does_not(pair):
    cert, key = pair
    listeners = _make_listeners(MagicMock(), _cfg(cert, key), 7070)
    assert listeners.public.config.ssl_certfile == str(cert)
    assert listeners.public.config.ssl_keyfile == str(key)
    assert listeners.admin.config.ssl_certfile is None


def test_without_tls_the_listener_is_plain():
    listeners = _make_listeners(MagicMock(), _cfg(), 7070)
    assert listeners.public.config.ssl_certfile is None


def test_server_context_floor_is_tls12(pair):
    """The direct proof of the floor. On OpenSSL 3 a client often cannot offer TLS 1.1 at all,
    so a failed handshake alone would not show that the server refuses it."""
    cert, key = pair
    config = _make_listeners(MagicMock(), _cfg(cert, key), 7070).public.config
    config.load()
    assert config.ssl.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_server_offers_only_modern_forward_secret_ciphers(pair):
    """uvicorn's default cipher string ("TLSv1") leaves TLS 1.2 with CBC-SHA1 suites and even
    enables NULL-encryption and anonymous ones; a custom client could choose those and send in
    the clear. Pin the list we set instead."""
    cert, key = pair
    config = _make_listeners(MagicMock(), _cfg(cert, key), 7070).public.config
    config.load()
    names = [c["name"] for c in config.ssl.get_ciphers() if c["protocol"] != "TLSv1.3"]
    assert names, "no TLS 1.2 suites at all"
    for name in names:
        assert name.startswith("ECDHE-") and ("GCM" in name or "CHACHA20" in name), name
        assert "NULL" not in name and "AECDH" not in name


def _client_context(**limits):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2          # never offer anything older
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    for name, value in limits.items():
        setattr(context, name, value)
    return context


def _handshake(port, **limits):
    context = _client_context(**limits)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        with context.wrap_socket(raw, server_hostname="localhost") as tls:
            return tls.version()


def test_handshake_tls12_and_13_succeed(pair):
    cert, key = pair
    with serve_in_thread(_stub_app(), cert=cert, key=key) as port:
        assert _handshake(port, maximum_version=ssl.TLSVersion.TLSv1_2) == "TLSv1.2"  # TLS 1.2-only client
        assert _handshake(port, minimum_version=ssl.TLSVersion.TLSv1_3) == "TLSv1.3"


def test_same_client_setup_reaches_a_tls12_server(pair):
    """The guard for the next test: the same code with TLS 1.2 allowed connects."""
    cert, key = pair
    with serve_in_thread(_stub_app(), cert=cert, key=key) as port:
        assert _handshake(port, minimum_version=ssl.TLSVersion.TLSv1_2,
                          maximum_version=ssl.TLSVersion.TLSv1_2)


def test_tls11_client_is_refused(pair):
    """A hand-written TLS 1.1 ClientHello (see tls11_hello_answer) gets no ServerHello."""
    cert, key = pair
    with serve_in_thread(_stub_app(), cert=cert, key=key) as port:
        answer = tls11_hello_answer(port)
    assert not answer.startswith(b"\x16"), "the server answered a TLS 1.1 hello with a ServerHello"


def test_the_guard_for_that_test_a_tls12_hello_does_get_a_server_hello(pair):
    """Proves the hello bytes are well formed: the same message with version 1.2 is answered."""
    cert, key = pair
    import tests.security.tls_fixtures as fx
    with serve_in_thread(_stub_app(), cert=cert, key=key) as port:
        answer = fx.tls11_hello_answer(port, version=b"\x03\x03")
    assert answer.startswith(b"\x16")


def test_plain_http_request_to_the_tls_port_gets_no_http_response(pair):
    cert, key = pair
    with serve_in_thread(_stub_app(), cert=cert, key=key) as port:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            raw.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
            raw.settimeout(3)
            try:
                reply = raw.recv(4096)
            except (socket.timeout, ConnectionResetError):
                reply = b""
    assert not reply.startswith(b"HTTP/")


def test_health_over_https_works(pair):
    cert, key = pair
    with serve_in_thread(_stub_app(), cert=cert, key=key) as port:
        r = httpx.get(f"https://127.0.0.1:{port}/health", verify=False, trust_env=False)
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_sign_in_over_tls_with_a_name_not_in_allowed_hosts(pair, tmp_wiki, home):
    """A direct-TLS name needs no allowed_hosts entry (that setting is for a proxy), and the
    cookie is Secure because the connection is HTTPS."""
    cert, key = pair
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    AuthStore.open(tmp_wiki).create_user("alice", "operator", GOOD, rules="length")
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()):
        app = create_app(wiki_root=tmp_wiki, bind_host="0.0.0.0")
        with serve_in_thread(app, cert=cert, key=key) as port:
            r = httpx.post(f"https://127.0.0.1:{port}/auth/login", verify=False, trust_env=False,
                           headers={"Host": "wiki.example.com", "Origin": "https://wiki.example.com"},
                           json={"username": "alice", "password": GOOD})
    assert r.status_code == 200, r.text
    assert "secure" in r.headers["set-cookie"].lower()


def test_startup_notice_gives_no_proxy_advice_with_tls(pair, capsys, tmp_wiki, home):
    cert, key = pair
    _auth_startup_notice(_cfg(cert, key, host="0.0.0.0"), tmp_wiki, "w", False)
    err = capsys.readouterr().err
    assert "proxy" not in err.lower() and "Error" not in err


def test_allow_plain_http_with_tls_warns_only_about_a_wide_admin_host(pair, capsys, tmp_wiki, home):
    cert, key = pair
    _auth_startup_notice(_cfg(cert, key, host="0.0.0.0", allow=True), tmp_wiki, "w", False)
    assert "plain HTTP beyond loopback" not in capsys.readouterr().err
    _auth_startup_notice(_cfg(cert, key, host="0.0.0.0", admin_host="0.0.0.0", allow=True),
                         tmp_wiki, "w", False)
    assert "plain HTTP beyond loopback" in capsys.readouterr().err


def test_startup_refuses_with_err_cfg_007(pair, capsys, tmp_path, tmp_wiki, home):
    cert, _ = pair
    with pytest.raises(typer.Exit) as raised:
        _auth_startup_notice(_cfg(cert, tmp_path / "missing.key"), tmp_wiki, "w", False)
    assert raised.value.exit_code != 0
    assert "ERR-CFG-007" in capsys.readouterr().err


def test_mcp_only_skips_the_tls_check(tmp_path, capsys, tmp_wiki, home):
    broken = _cfg(tmp_path / "no.pem", tmp_path / "no.key")
    _auth_startup_notice(broken, tmp_wiki, "w", True)             # no HTTP surface, no check
    assert "ERR-CFG-007" not in capsys.readouterr().err


def test_the_startup_notice_leaves_the_expiry_warning_to_the_watch(tmp_path, capsys, tmp_wiki,
                                                                   home, caplog):
    """The daily watch warns as soon as it starts; warning here too printed it twice."""
    cert, key = make_tls_pair(tmp_path / "soon", days=5)
    with caplog.at_level("WARNING"):
        _auth_startup_notice(_cfg(cert, key), tmp_wiki, "w", False)
    assert not any("restart" in m.lower() for m in caplog.messages)


def test_the_lifespan_starts_a_certificate_watch_when_tls_is_on(pair, tmp_wiki, home):
    cert, key = pair
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "")
                      + f'\n[server]\ntls_cert = "{cert.as_posix()}"\ntls_key = "{key.as_posix()}"'
                        "\n[auth]\nenforce = true\n")
    started = []

    async def fake_watch(cfg, **kw):
        started.append(cfg.server.tls_cert)
        import asyncio
        await asyncio.sleep(3600)

    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch("synthadoc.auth.tls.watch_certificate", fake_watch):
        with TestClient(create_app(wiki_root=tmp_wiki)):
            pass
    from pathlib import Path
    assert [Path(p) for p in started] == [cert]
