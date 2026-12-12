# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which web pages may call the API from a browser."""
import pytest
from fastapi.testclient import TestClient

from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
DEV = "http://localhost:5173"
OBSIDIAN = "app://obsidian.md"


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))


def _app(wiki, *, enforce, extra=""):
    config = wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + f"\n[auth]\nenforce = {'true' if enforce else 'false'}\n" + extra)
    return TestClient(create_app(wiki_root=wiki), base_url=BASE)


def preflight(client, origin):
    return client.options("/status", headers={"Origin": origin,
                                              "Access-Control-Request-Method": "GET",
                                              "Access-Control-Request-Headers": "authorization"})


def allowed(response, origin):
    return response.headers.get("access-control-allow-origin") == origin


def test_with_enforcement_on_a_dev_server_origin_is_refused(tmp_wiki, home):
    with _app(tmp_wiki, enforce=True) as client:
        assert not allowed(preflight(client, DEV), DEV)
        assert allowed(preflight(client, OBSIDIAN), OBSIDIAN)
        assert allowed(preflight(client, BASE), BASE)


def test_with_enforcement_off_the_dev_origins_stay(tmp_wiki, home):
    with _app(tmp_wiki, enforce=False) as client:
        assert allowed(preflight(client, DEV), DEV)


def test_cors_origins_adds_one_under_enforcement(tmp_wiki, home):
    extra = '\n[server]\ncors_origins = ["http://localhost:5173"]\n'
    with _app(tmp_wiki, enforce=True, extra=extra) as client:
        assert allowed(preflight(client, DEV), DEV)
        assert not allowed(preflight(client, "http://localhost:3000"), "http://localhost:3000")


def test_credentials_are_never_allowed(tmp_wiki, home):
    with _app(tmp_wiki, enforce=True) as client:
        assert "access-control-allow-credentials" not in preflight(client, OBSIDIAN).headers
