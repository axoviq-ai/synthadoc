# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Cross-wiki calls reach a peer that serves TLS, and keep verifying every other peer."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI

from synthadoc.agents.cross_wiki_query_agent import CrossWikiQueryAgent, _RetrieveResponse
from synthadoc.cli._local import LocalServer
from synthadoc.cli._wiki import peer_base_url, peer_server
from synthadoc.integration.http_server import _cw_fetch_peer_epochs
from tests.security.tls_fixtures import make_tls_pair, serve_in_thread

HEAD = '[agents]\ndefault = { provider = "gemini", model = "m" }\n'
PAYLOAD = {"wiki_name": "peer", "pages": [{"slug": "p", "title": "P", "score": 1.0, "content": "c"}],
           "purpose_summary": "x", "routing_warning": ""}


def _peer_app():
    app = FastAPI()

    @app.post("/retrieve")
    def retrieve():
        return PAYLOAD

    @app.get("/epoch")
    def epoch():
        return {"epoch": 7}
    return app


def _config(root, port, cert=None, key=None):
    (root / ".synthadoc").mkdir(parents=True, exist_ok=True)
    tls = f'tls_cert = "{cert.as_posix()}"\ntls_key = "{key.as_posix()}"\n' if cert else ""
    (root / ".synthadoc" / "config.toml").write_text(HEAD + f"[server]\nport = {port}\n{tls}",
                                                    encoding="utf-8")
    return root


def _agent():
    return CrossWikiQueryAgent(provider=MagicMock(), registry={}, own_wiki_name="coordinator")


# ── which URL, which verify ───────────────────────────────────────────────────────────────
def test_peer_with_tls_config_gets_https_and_no_verify(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    entry = {"port": 7071, "path": str(_config(tmp_path / "p", 7071, cert, key))}
    assert peer_server(entry) == LocalServer("https://127.0.0.1:7071", False)


def test_peer_registered_as_ipv6_loopback_keeps_its_own_address_plain_and_verified(tmp_path):
    """A server bound to ::1 is not reachable at 127.0.0.1, so its URL is not rewritten; TLS
    peers are 127.0.0.1 only in 1.6.0 and this one fails closed, never unverified."""
    cert, key = make_tls_pair(tmp_path / "tls")
    entry = {"port": 7071, "host": "::1", "path": str(_config(tmp_path / "p", 7071, cert, key))}
    assert peer_server(entry) == LocalServer("http://[::1]:7071", True)


def test_peer_without_tls_stays_plain(tmp_path):
    entry = {"port": 7071, "path": str(_config(tmp_path / "p", 7071))}
    assert peer_server(entry) == LocalServer("http://127.0.0.1:7071", True)


def test_peer_with_a_non_loopback_host_stays_plain_and_verified(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    entry = {"port": 7071, "host": "192.0.2.1", "path": str(_config(tmp_path / "p", 7071, cert, key))}
    assert peer_server(entry) == LocalServer("http://192.0.2.1:7071", True)


@pytest.mark.parametrize("path", [None, "missing"])
def test_peer_with_missing_config_falls_back_to_plain(tmp_path, path):
    entry = {"port": 7071}
    if path:
        entry["path"] = str(tmp_path / path)
    assert peer_server(entry) == LocalServer("http://127.0.0.1:7071", True)


def test_peer_with_invalid_config_falls_back_to_plain(tmp_path):
    root = tmp_path / "p"
    (root / ".synthadoc").mkdir(parents=True)
    (root / ".synthadoc" / "config.toml").write_text("[server\nnot toml", encoding="utf-8")
    assert peer_server({"port": 7071, "path": str(root)}) == LocalServer("http://127.0.0.1:7071", True)


def test_peer_base_url_is_a_string_that_carries_its_verify_value(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    url = peer_base_url({"port": 7071, "path": str(_config(tmp_path / "p", 7071, cert, key))})
    assert url == "https://127.0.0.1:7071" and url.verify is False
    plain = peer_base_url({"port": 7072})
    assert plain == "http://127.0.0.1:7072" and plain.verify is True


def test_a_plain_string_is_always_verified():
    from synthadoc.cli._local import verify_for
    assert verify_for("https://127.0.0.1:7071") is True          # safe default: only our own URL relaxes


# ── real calls ────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_plain_coordinator_queries_a_tls_peer(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    with serve_in_thread(_peer_app(), cert=cert, key=key) as port:
        entry = {"port": port, "path": str(_config(tmp_path / "p", port, cert, key))}
        result = await _agent()._fetch_retrieve(peer_base_url(entry), "q?", ["q?"])
    assert isinstance(result, _RetrieveResponse) and result.wiki_name == "peer"


@pytest.mark.asyncio
async def test_tls_coordinator_queries_a_plain_peer(tmp_path):
    with serve_in_thread(_peer_app()) as port:
        entry = {"port": port, "path": str(_config(tmp_path / "p", port))}
        result = await _agent()._fetch_retrieve(peer_base_url(entry), "q?", ["q?"])
    assert result.wiki_name == "peer"


@pytest.mark.asyncio
async def test_a_plain_string_url_to_a_tls_peer_is_refused_by_the_certificate_check(tmp_path):
    """Nothing relaxes verification unless the URL came from peer_base_url."""
    cert, key = make_tls_pair(tmp_path / "tls")
    with serve_in_thread(_peer_app(), cert=cert, key=key) as port:
        with pytest.raises(Exception):
            await _agent()._fetch_retrieve(f"https://127.0.0.1:{port}", "q?", ["q?"])


@pytest.mark.asyncio
async def test_epoch_check_reaches_a_tls_peer(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    with serve_in_thread(_peer_app(), cert=cert, key=key) as port:
        registry = {"peer": {"port": port, "path": str(_config(tmp_path / "p", port, cert, key))}}
        epochs = await _cw_fetch_peer_epochs(registry, "coordinator", 3)
    assert epochs == {"coordinator": 3, "peer": 7}
