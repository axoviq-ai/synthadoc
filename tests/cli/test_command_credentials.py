# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""stop and status send the CLI's credential when enforcement is on."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from synthadoc.auth.admin_key import ensure_admin_key
from synthadoc.cli import _credentials

KEY = "sd_" + "a" * 12 + "_" + "b" * 64
BASE = '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'


@pytest.fixture
def wiki(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    for name in ("SYNTHADOC_API_KEY", "SYNTHADOC_API_KEY_FILE", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_wiki / ".synthadoc" / "config.toml").write_text(BASE + "[auth]\nenforce = true\n")
    return tmp_wiki


def test_stop_sends_the_env_key_to_the_public_url(wiki, monkeypatch):
    from synthadoc.cli.stop import _stop_wiki
    monkeypatch.setenv("SYNTHADOC_API_KEY", KEY)
    ok = MagicMock(status_code=200)
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki), \
            patch("synthadoc.cli.stop.httpx.post", return_value=ok) as post:
        assert _stop_wiki("w") is True
    assert post.call_args.args[0] == "http://127.0.0.1:7070/shutdown"
    assert post.call_args.kwargs["headers"] == {"Authorization": f"Bearer {KEY}"}


def test_stop_sends_the_admin_key_to_the_admin_url(wiki, monkeypatch):
    from synthadoc.cli.stop import _stop_wiki
    made = ensure_admin_key(wiki)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    ok = MagicMock(status_code=200)
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki), \
            patch("synthadoc.cli.stop.httpx.post", return_value=ok) as post:
        assert _stop_wiki("w") is True
    assert post.call_args.args[0] == "http://127.0.0.1:17070/shutdown"
    assert post.call_args.kwargs["headers"] == {
        "Authorization": "Bearer " + made.secret.reveal().decode()}


def test_stop_without_a_credential_sends_nothing_and_says_why(wiki, capsys):
    from synthadoc.cli.stop import _stop_wiki
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki), \
            patch("synthadoc.cli.stop.httpx.post") as post:
        assert _stop_wiki("w") is False
    post.assert_not_called()
    assert "no key" in capsys.readouterr().out.lower()


def test_status_all_never_sends_the_env_key_to_every_wiki(wiki, monkeypatch):
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    monkeypatch.setenv("SYNTHADOC_API_KEY", KEY)
    registry = {"w": {"port": 7070, "path": str(wiki)}}
    seen = {}

    def fake_get(url, **kw):
        seen.update(url=url, headers=kw.get("headers"))
        return httpx.Response(401, json={"detail": "Authentication required"})

    with patch("synthadoc.cli.status.read_registry_all", return_value=registry),             patch("synthadoc.cli._wiki.probe_port", return_value=True),             patch("httpx.get", side_effect=fake_get):
        result = CliRunner().invoke(app, ["status", "--all"])
    assert result.exit_code == 0 and "running" in result.output
    assert not seen["headers"] and seen["url"] == "http://127.0.0.1:7070/status"


def test_status_all_sends_each_wikis_own_admin_key_to_its_admin_url(wiki, monkeypatch):
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    made = ensure_admin_key(wiki)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    registry = {"w": {"port": 7070, "path": str(wiki)}}
    seen = {}

    def fake_get(url, **kw):
        seen.update(url=url, headers=kw.get("headers"))
        return httpx.Response(401, json={"detail": "Authentication required"})

    with patch("synthadoc.cli.status.read_registry_all", return_value=registry), \
            patch("synthadoc.cli._wiki.probe_port", return_value=True), \
            patch("httpx.get", side_effect=fake_get):
        result = CliRunner().invoke(app, ["status", "--all"])
    assert result.exit_code == 0 and "running" in result.output
    assert seen["url"] == "http://127.0.0.1:17070/status"
    assert seen["headers"] == {"Authorization": "Bearer " + made.secret.reveal().decode()}


def test_stop_does_not_send_the_admin_key_when_the_server_does_not_prove_it_holds_it(wiki, monkeypatch):
    from synthadoc.cli.stop import _stop_wiki
    ensure_admin_key(wiki)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: False)
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki),             patch("synthadoc.cli.stop.httpx.post", side_effect=httpx.ConnectError("down")) as post:
        assert _stop_wiki("w") is False
    assert not post.call_args.kwargs.get("headers")


def test_stop_ignores_the_proxy_settings(wiki, monkeypatch):
    from synthadoc.cli.stop import _stop_wiki
    monkeypatch.setenv("SYNTHADOC_API_KEY", KEY)
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki), \
            patch("synthadoc.cli.stop.httpx.post", return_value=MagicMock(status_code=200)) as post:
        _stop_wiki("w")
    assert post.call_args.kwargs["trust_env"] is False


def test_stop_all_never_sends_the_env_key_to_every_wiki(wiki, monkeypatch, capsys):
    from synthadoc.cli.stop import stop_cmd
    monkeypatch.setenv("SYNTHADOC_API_KEY", KEY)
    with patch("synthadoc.cli.stop.read_registry_all", return_value={"w": {}}), \
            patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki), \
            patch("synthadoc.cli.stop.httpx.post") as post:
        stop_cmd(wiki=None, all_wikis=True)
    post.assert_not_called()                     # no admin key here, and the env key stays home
    assert "synthadoc stop -w w" in capsys.readouterr().out


def test_stop_all_still_uses_each_wikis_own_admin_key(wiki, monkeypatch):
    from synthadoc.cli.stop import stop_cmd
    made = ensure_admin_key(wiki)
    monkeypatch.setenv("SYNTHADOC_API_KEY", KEY)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    with patch("synthadoc.cli.stop.read_registry_all", return_value={"w": {}}), \
            patch("synthadoc.cli.stop.resolve_wiki_path", return_value=wiki), \
            patch("synthadoc.cli.stop.httpx.post", return_value=MagicMock(status_code=200)) as post:
        stop_cmd(wiki=None, all_wikis=True)
    assert post.call_args.kwargs["headers"] == {
        "Authorization": "Bearer " + made.secret.reveal().decode()}
