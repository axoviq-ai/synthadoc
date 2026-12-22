# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
import httpx
import pytest
import typer
from unittest.mock import patch, MagicMock
from typer.testing import CliRunner
from synthadoc.cli.main import app

runner = CliRunner()


def _patch_server_url(url="http://127.0.0.1:7777"):
    from synthadoc.cli._local import LocalServer
    return patch("synthadoc.cli._http.server_local",
                 return_value=(LocalServer(url, not url.startswith("https://")), None))


def _patch_resolve_wiki():
    return patch("synthadoc.cli._wiki.resolve_wiki", return_value="my-wiki")


def _patch_httpx_get_ok():
    mock = MagicMock(return_value=MagicMock(status_code=200))
    return patch("synthadoc.cli.web.httpx.get", mock)


def test_web_cmd_no_browser_prints_url():
    """--no-browser must print URL without opening browser."""
    with _patch_resolve_wiki(), _patch_server_url(), _patch_httpx_get_ok():
        result = runner.invoke(app, ["web", "-w", "my-wiki", "--no-browser"])
    assert "http://127.0.0.1:7777/app" in result.output
    assert "(--no-browser" in result.output


def test_web_cmd_with_tls_checks_the_server_unverified_and_says_which_name_to_use():
    """The server's certificate names the public address, not 127.0.0.1: the readiness check
    skips the name check for that literal address and the user is told what to open."""
    mock = MagicMock(return_value=MagicMock(status_code=200))
    with _patch_resolve_wiki(), _patch_server_url("https://127.0.0.1:7777"), \
         patch("synthadoc.cli.web.httpx.get", mock):
        result = runner.invoke(app, ["web", "-w", "my-wiki", "--no-browser"])
    assert mock.call_args.kwargs["verify"] is False
    out = result.output
    assert "certificate" in out.lower()
    # the address that would warn is not offered as the web UI address
    assert "https://127.0.0.1:7777/app" not in out
    # the user is shown the form to use, with this server's port, for both kinds of setup
    assert "https://localhost:7777/app" in out
    assert "https://wiki.example.com/app" in out


def test_web_cmd_with_tls_does_not_open_a_browser_that_would_warn():
    """The certificate does not name 127.0.0.1, so the browser would warn every time: print
    the address and the reason, and leave opening to the user."""
    opened = []
    mock = MagicMock(return_value=MagicMock(status_code=200))
    with _patch_resolve_wiki(), _patch_server_url("https://127.0.0.1:7777"), \
         patch("synthadoc.cli.web.httpx.get", mock), \
         patch("synthadoc.cli.web.webbrowser.open", side_effect=lambda u: opened.append(u)):
        result = runner.invoke(app, ["web", "-w", "my-wiki"])
    assert opened == [] and "browser not opened" in result.output.lower()


def test_web_cmd_opens_browser_by_default():
    """Without --no-browser, webbrowser.open must be called."""
    opened = []
    with _patch_resolve_wiki(), _patch_server_url(), _patch_httpx_get_ok(), \
         patch("synthadoc.cli.web.webbrowser.open", side_effect=lambda u: opened.append(u)):
        runner.invoke(app, ["web", "-w", "my-wiki"])
    assert any("/app" in u for u in opened)


def test_web_cmd_port_from_config():
    """Port must come from the wiki config (server_url), not a CLI flag."""
    with _patch_resolve_wiki(), _patch_server_url("http://127.0.0.1:9090"), \
         _patch_httpx_get_ok():
        result = runner.invoke(app, ["web", "-w", "my-wiki", "--no-browser"])
    assert "9090" in result.output


def test_web_cmd_connect_error_exits():
    """ConnectError must exit with a helpful message (server not running)."""
    with _patch_resolve_wiki(), _patch_server_url(), \
         patch("synthadoc.cli.web.httpx.get", side_effect=httpx.ConnectError("refused")), \
         patch("synthadoc.cli._http._no_server", side_effect=typer.Exit(1)):
        result = runner.invoke(app, ["web", "-w", "my-wiki"])
    assert result.exit_code != 0


def test_web_cmd_request_error_proceeds():
    """Other RequestError (e.g. ReadTimeout) must NOT exit — server is running."""
    opened = []
    with _patch_resolve_wiki(), _patch_server_url(), \
         patch("synthadoc.cli.web.httpx.get", side_effect=httpx.ReadTimeout("timeout")), \
         patch("synthadoc.cli.web.webbrowser.open", side_effect=lambda u: opened.append(u)):
        result = runner.invoke(app, ["web", "-w", "my-wiki"])
    assert any("/app" in u for u in opened)
