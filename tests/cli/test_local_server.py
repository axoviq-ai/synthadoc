# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Every call from this machine to its own server goes through one helper, so it follows
``[server] tls_cert`` and relaxes certificate checking only for the literal 127.0.0.1."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from synthadoc.cli import _credentials, _http, _wiki
from synthadoc.cli._credentials import Target, target_for
from synthadoc.cli._local import (LocalServer, local_server, local_server_for, probe_loopback,
                                  wiki_uses_tls)
from synthadoc.config import AgentConfig, AgentsConfig, AuthConfig, Config, ServerConfig
from tests.security.tls_fixtures import make_tls_pair, serve_in_thread

HEAD = '[agents]\ndefault = { provider = "gemini", model = "m" }\n'


def _cfg(port=7070, tls=False, enforce=False):
    server = ServerConfig(port=port, tls_cert="/c/a.pem" if tls else "", tls_key="/c/a.key" if tls else "")
    return Config(agents=AgentsConfig(default=AgentConfig(provider="gemini", model="m")),
                  server=server, auth=AuthConfig(enforce=enforce))


def _app(seen=None):
    app = FastAPI()

    @app.get("/health")
    def health():
        if seen is not None:
            seen.append("health")
        return {"status": "ok"}

    @app.get("/status")
    def status():
        return {"wiki": str(_app.root), "pages": 3, "jobs_pending": 0, "jobs_total": 0}

    @app.post("/shutdown")
    def shutdown():
        return {"ok": True}

    return app


def _wiki_root(tmp_path, port, cert=None, key=None):
    root = tmp_path / "wiki"
    (root / ".synthadoc").mkdir(parents=True, exist_ok=True)
    tls = f'tls_cert = "{cert.as_posix()}"\ntls_key = "{key.as_posix()}"\n' if cert else ""
    (root / ".synthadoc" / "config.toml").write_text(
        HEAD + f"[server]\nport = {port}\n{tls}", encoding="utf-8")
    _app.root = root
    return root


# ── the helper ────────────────────────────────────────────────────────────────────────────
def test_plain_when_tls_off():
    assert local_server(7070, False) == LocalServer("http://127.0.0.1:7070", True)


def test_tls_when_configured():
    assert local_server(7071, True) == LocalServer("https://127.0.0.1:7071", False)


@pytest.mark.parametrize("port", [1, 7070, 65535])
@pytest.mark.parametrize("tls", [False, True])
def test_only_the_literal_loopback_is_ever_unverified(port, tls):
    server = local_server(port, tls)
    if server.verify is False:
        assert server.url.startswith("https://127.0.0.1:")


def test_local_server_for_reads_the_config():
    assert local_server_for(_cfg(7072, tls=True)).url == "https://127.0.0.1:7072"
    assert local_server_for(_cfg(7072)).url == "http://127.0.0.1:7072"


def test_target_for_carries_url_and_verify_with_enforcement_off():
    target = target_for(Path("."), _cfg(7073, tls=True))
    assert target == Target("https://127.0.0.1:7073", {}, "none", False)
    assert target_for(Path("."), _cfg(7073)).verify is True


def test_target_for_env_key_route_uses_the_tls_url(monkeypatch):
    monkeypatch.setenv("SYNTHADOC_API_KEY", "sd_" + "a" * 12 + "_" + "b" * 64)
    target = target_for(Path("."), _cfg(7074, tls=True, enforce=True))
    assert target.kind == "env" and target.url == "https://127.0.0.1:7074" and target.verify is False


def test_the_admin_route_stays_plain_and_verified(monkeypatch):
    monkeypatch.delenv("SYNTHADOC_API_KEY", raising=False)
    monkeypatch.delenv("SYNTHADOC_API_KEY_FILE", raising=False)
    monkeypatch.setattr(_credentials.admin_key, "read_admin_key",
                        lambda root: SimpleNamespace(reveal=lambda: "sda_x"))
    monkeypatch.setattr(_credentials.admin_key, "clean_key", lambda k: k)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    target = target_for(Path("."), _cfg(7075, tls=True, enforce=True))
    assert target.kind == "admin" and target.url.startswith("http://") and target.verify is True


# ── what the config says ──────────────────────────────────────────────────────────────────
def test_wiki_uses_tls_reads_config_or_gives_none(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    assert wiki_uses_tls(_wiki_root(tmp_path / "a", 1, cert, key)) is True
    assert wiki_uses_tls(_wiki_root(tmp_path / "b", 1)) is False
    assert wiki_uses_tls(tmp_path / "missing") is None
    broken = tmp_path / "c"
    (broken / ".synthadoc").mkdir(parents=True)
    (broken / ".synthadoc" / "config.toml").write_text("this is [not toml", encoding="utf-8")
    assert wiki_uses_tls(broken) is None


# ── probes ────────────────────────────────────────────────────────────────────────────────
def test_probe_loopback_sees_a_tls_server_a_plain_one_and_nothing(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    with serve_in_thread(_app(), cert=cert, key=key) as tls_port, serve_in_thread(_app()) as plain_port:
        assert probe_loopback(tls_port) is True            # scheme unknown: tries both
        assert probe_loopback(plain_port) is True
        assert probe_loopback(tls_port, tls=True) is True
        assert probe_loopback(plain_port, tls=False) is True
    from tests.security.tls_fixtures import free_port
    assert probe_loopback(free_port()) is False


def test_probe_with_a_known_scheme_tries_only_that_scheme(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    seen = []
    with serve_in_thread(_app(seen), cert=cert, key=key) as tls_port, \
            serve_in_thread(_app(seen)) as plain_port:
        assert probe_loopback(tls_port, tls=False) is False      # no fall back to the other scheme
        assert probe_loopback(plain_port, tls=True) is False
        assert seen == []                                        # no request ever reached an app
        assert probe_loopback(plain_port, tls=False) is True
        assert seen == ["health"]


def test_probe_port_is_the_same_probe(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    with serve_in_thread(_app(), cert=cert, key=key) as port:
        assert _wiki.probe_port(port) is True
        assert _wiki.probe_port(port, tls=True) is True


# ── the commands ──────────────────────────────────────────────────────────────────────────
@pytest.fixture
def tls_wiki(tmp_path, monkeypatch):
    """A wiki whose server speaks TLS, registered as "w"."""
    cert, key = make_tls_pair(tmp_path / "tls")
    with serve_in_thread(_app(), cert=cert, key=key) as port:
        root = _wiki_root(tmp_path, port, cert, key)
        monkeypatch.setattr(_http, "resolve_wiki_path", lambda wiki: root)
        monkeypatch.setattr("synthadoc.cli.stop.resolve_wiki_path", lambda wiki: root)
        yield SimpleNamespace(root=root, port=port)


def test_http_helpers_reach_a_tls_server(tls_wiki):
    assert _http.get("w", "/health") == {"status": "ok"}
    local, _cfg_ = _http.server_local("w")
    assert local.url == f"https://127.0.0.1:{tls_wiki.port}" and local.verify is False


def test_stop_reaches_a_tls_server(tls_wiki, capsys):
    from synthadoc.cli.stop import _stop_wiki
    assert _stop_wiki("w") is True
    assert "stopped" in capsys.readouterr().out


def test_status_all_lists_a_tls_wiki_as_running(tls_wiki, capsys):
    from synthadoc.cli.status import render_status_all
    render_status_all({"w": {"port": tls_wiki.port, "path": str(tls_wiki.root)}})
    line = [l for l in capsys.readouterr().out.splitlines() if l.startswith("w ")][0]
    assert "running" in line and "3" in line


# ── small hardening found in review ───────────────────────────────────────────────────────
def test_local_url_survives_copy_and_pickle():
    import copy
    import pickle
    from synthadoc.cli._local import LocalUrl, verify_for
    url = LocalUrl("https://127.0.0.1:7070", False)
    for clone in (copy.copy(url), copy.deepcopy(url), pickle.loads(pickle.dumps(url))):
        assert clone == url and verify_for(clone) is False


def test_a_blank_tls_cert_means_plain_like_the_server_reads_it(tmp_path):
    root = tmp_path / "w"
    (root / ".synthadoc").mkdir(parents=True)
    (root / ".synthadoc" / "config.toml").write_text('[server]\ntls_cert = "   "\n', encoding="utf-8")
    assert wiki_uses_tls(root) is False


def test_probe_scheme_says_which_scheme_answered(tmp_path):
    from synthadoc.cli._local import probe_scheme
    cert, key = make_tls_pair(tmp_path)
    with serve_in_thread(_app(), cert=cert, key=key) as tls_port:
        assert probe_scheme(tls_port) is True
    with serve_in_thread(_app()) as plain_port:
        assert probe_scheme(plain_port) is False
    from tests.security.tls_fixtures import free_port
    assert probe_scheme(free_port(), timeout=0.3) is None


def test_status_all_with_an_unreadable_config_still_shows_a_tls_server_running(tmp_path, monkeypatch, capsys):
    from synthadoc.cli.status import render_status_all
    cert, key = make_tls_pair(tmp_path / "t")
    root = tmp_path / "w"
    root.mkdir()                                          # no .synthadoc/config.toml: scheme unknown
    _app.root = root
    with serve_in_thread(_app(), cert=cert, key=key) as port:
        render_status_all({"w": {"path": str(root), "port": port}})
    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if line.startswith("w "))
    assert row.split()[2] == "running" and row.split()[3] == "3"   # pages came from /status over https


def test_web_command_ignores_proxy_settings():
    from unittest.mock import MagicMock, patch
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    mock = MagicMock()
    with patch("synthadoc.cli._wiki.resolve_wiki", return_value="w"), \
         patch("synthadoc.cli._http.server_local", return_value=(LocalServer("http://127.0.0.1:1", True), None)), \
         patch("synthadoc.cli.web.httpx.get", mock):
        CliRunner().invoke(app, ["web", "-w", "w", "--no-browser"])
    assert mock.call_args.kwargs["trust_env"] is False
