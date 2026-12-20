# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The Docker health check follows ``[server] tls_cert`` in the wiki's config."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from fastapi import FastAPI

from tests.security.tls_fixtures import free_port, make_tls_pair, serve_in_thread

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "healthcheck.py"


def _load():
    spec = importlib.util.spec_from_file_location("synthadoc_healthcheck", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config(tmp_path, body):
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _app():
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}
    return app


def test_plain_config_gives_http_localhost(tmp_path):
    url, verify = _load().health_url(_config(tmp_path, "[server]\nport = 7071\n"))
    assert (url, verify) == ("http://localhost:7071/health", True)


def test_tls_config_gives_https_loopback_unverified(tmp_path):
    body = '[server]\nport = 7072\ntls_cert = "/certs/a.pem"\ntls_key = "/certs/a.key"\n'
    assert _load().health_url(_config(tmp_path, body)) == ("https://127.0.0.1:7072/health", False)


def test_default_port_is_7070(tmp_path):
    assert _load().health_url(_config(tmp_path, ""))[0] == "http://localhost:7070/health"


def test_main_is_healthy_for_a_tls_server_and_not_for_nothing(tmp_path):
    cert, key = make_tls_pair(tmp_path / "tls")
    module = _load()
    with serve_in_thread(_app(), cert=cert, key=key) as port:
        body = f'[server]\nport = {port}\ntls_cert = "{cert.as_posix()}"\ntls_key = "{key.as_posix()}"\n'
        assert module.main([str(_config(tmp_path, body))]) == 0
    nothing = f'[server]\nport = {free_port()}\n'
    assert module.main([str(_config(tmp_path, nothing))]) == 1


def test_main_is_healthy_for_a_plain_server(tmp_path):
    module = _load()
    with serve_in_thread(_app()) as port:
        # "localhost" may resolve to ::1 first; urllib tries every address, so this works either way
        assert module.main([str(_config(tmp_path, f"[server]\nport = {port}\n"))]) == 0


def test_a_missing_config_is_unhealthy(tmp_path):
    assert _load().main([str(tmp_path / "none.toml")]) == 1


def test_https_docs_tell_remote_clients_how_to_reach_the_port():
    """The point of built-in HTTPS is clients on other machines: the section must not leave the
    port published on this host only."""
    text = (ROOT / "docs" / "docker-deploy.md").read_text(encoding="utf-8")
    section = text[text.index("**HTTPS without a proxy.**"):]
    section = section[:section.index("**`allow_external_paths`")]
    assert "stays `127.0.0.1:7070:7070`" not in section
    assert "0.0.0.0:7070:7070" in section or "0.0.0.0:443:7070" in section


def test_dockerfile_copies_the_script_and_uses_it():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    final = text.split("FROM ")[-1]                       # the runtime stage
    assert re.search(r"COPY\s+(--\S+\s+)*scripts/healthcheck\.py\s+\S*healthcheck\S*", final)
    health = re.search(r"HEALTHCHECK(?:[^\n]*\\\n)*[^\n]*", final).group(0)   # with its continuation lines
    assert "healthcheck" in health and "tomllib" not in health
    assert "scripts/" not in (ROOT / ".dockerignore").read_text(encoding="utf-8")


def test_a_blank_tls_cert_is_plain(tmp_path):
    body = '[server]\nport = 7072\ntls_cert = "  "\n'
    assert _load().health_url(_config(tmp_path, body)) == ("http://localhost:7072/health", True)


def _app_saying(body):
    app = FastAPI()

    @app.get("/health")
    def health():
        return body
    return app


def test_a_degraded_answer_is_not_healthy_even_though_the_status_is_200(tmp_path):
    """With sign-in on and an unusable secret folder the server answers 200 but says degraded."""
    module = _load()
    with serve_in_thread(_app_saying({"status": "degraded", "reason": "secret storage"})) as port:
        assert module.main([str(_config(tmp_path, f"[server]\nport = {port}\n"))]) == 1


def test_an_ok_answer_and_an_older_server_with_no_body_are_both_healthy(tmp_path):
    module = _load()
    for body in ({"status": "ok"}, {}, ["unexpected"]):
        with serve_in_thread(_app_saying(body)) as port:
            assert module.main([str(_config(tmp_path, f"[server]\nport = {port}\n"))]) == 0
