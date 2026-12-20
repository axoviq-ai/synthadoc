# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""What ``serve`` says about authentication at startup."""
from __future__ import annotations

import pytest
import typer

from synthadoc.auth.store import AuthStore
from synthadoc.cli.serve import _auth_startup_notice
from synthadoc.config import AgentConfig, AgentsConfig, AuthConfig, Config, ServerConfig


@pytest.fixture
def wiki(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    root.mkdir()
    return root


def _cfg(enforce, host="127.0.0.1"):
    agents = AgentsConfig(default=AgentConfig(provider="gemini", model="m"))
    return Config(agents=agents, server=ServerConfig(host=host), auth=AuthConfig(enforce=enforce))


def _say(capsys, wiki, enforce, host="127.0.0.1", mcp_only=False):
    _auth_startup_notice(_cfg(enforce, host), wiki, "my-wiki", mcp_only)
    out = capsys.readouterr()
    assert out.out == ""                       # stdout belongs to MCP in stdio mode
    return out.err


def test_off_on_loopback_says_nothing(capsys, wiki, tmp_path):
    assert _say(capsys, wiki, False) == ""
    assert not (tmp_path / "home").exists()


def test_off_on_an_external_address_keeps_the_warning(capsys, wiki):
    err = _say(capsys, wiki, False, "0.0.0.0")
    assert "reachable from the network" in err and "Sign-in is off" in err


def test_on_notice_is_one_accurate_line(capsys, wiki):
    AuthStore.open(wiki).create_key("ci", ("read",))
    err = _say(capsys, wiki, True)
    assert "Authentication is ON" in err and "full access" not in err
    # chat sessions have owners now: the notice must not say every key sees every session
    assert "chat session" not in err
    # the plugin reads a key file now, so it is no longer listed as sending no key
    assert "Obsidian plugin" not in err
    assert "no active API key" not in err and "reachable from the network" not in err


def test_on_without_a_key_says_how_to_make_one(capsys, wiki, tmp_path):
    err = _say(capsys, wiki, True)
    assert "no active API key" in err
    assert "synthadoc key create --name <name> --role admin -w my-wiki" in err
    assert not (tmp_path / "home").exists()


def test_external_paths_with_enforcement_on_are_called_out(capsys, wiki):
    AuthStore.open(wiki).create_key("ci", ("read",))
    cfg = _cfg(True)
    cfg.server.allow_external_paths = True
    _auth_startup_notice(cfg, wiki, "my-wiki", False)
    err = capsys.readouterr().err
    assert "allow_external_paths" in err and "write" in err
    assert "allow_external_paths" not in _say(capsys, wiki, True)


def test_the_hint_quotes_a_path_with_spaces(capsys, wiki):
    _auth_startup_notice(_cfg(True), wiki, "C:/my wikis/a", False)
    assert '-w "C:/my wikis/a"' in capsys.readouterr().err


def test_on_external_with_the_opt_out_warns_of_plain_http(capsys, wiki):
    cfg = _cfg(True, "0.0.0.0")
    cfg.server.allow_plain_http = True
    _auth_startup_notice(cfg, wiki, "my-wiki", False)
    err = capsys.readouterr().err
    assert "plain HTTP" in err and "TLS" in err
    assert "Sign-in is off" not in err


def test_mcp_stdio_has_nothing_to_report_when_on(capsys, wiki):
    assert _say(capsys, wiki, True, mcp_only=True) == ""


def test_unusable_secret_storage_stops_without_naming_paths(capsys, wiki, tmp_path):
    AuthStore.open(wiki).create_key("ci", ("read",))
    moved = tmp_path / "moved-wiki"
    wiki.rename(moved)                          # secrets are still bound to the old folder
    with pytest.raises(typer.Exit) as exit_info:
        _auth_startup_notice(_cfg(True), moved, "my-wiki", False)
    assert exit_info.value.exit_code == 1
    err = capsys.readouterr().err
    assert "rebind" in err and str(tmp_path) not in err


GOOD = "correct horse battery staple"


def test_an_enabled_user_is_enough_so_there_is_no_warning(capsys, wiki):
    AuthStore.open(wiki).create_user("alice", "viewer", GOOD, rules="length")
    assert "no active API key" not in _say(capsys, wiki, True)


def test_only_a_disabled_user_still_warns_and_names_both_commands(capsys, wiki):
    store = AuthStore.open(wiki)
    store.create_user("alice", "viewer", GOOD, rules="length")
    store.disable_user("alice")
    err = _say(capsys, wiki, True)
    assert "no active API key and no enabled user" in err
    assert "synthadoc key create --name <name> --role admin -w my-wiki" in err
    assert "synthadoc user add --name <name> --role admin -w my-wiki" in err


def test_the_opt_out_shows_one_plain_http_warning_not_two(capsys, wiki):
    cfg = _cfg(True, "0.0.0.0")
    cfg.server.allow_plain_http = True
    _auth_startup_notice(cfg, wiki, "my-wiki", False)
    err = capsys.readouterr().err
    assert err.count("plain HTTP") == 1 and "The connection is plain HTTP" not in err


def test_on_says_what_is_required_and_nothing_stale(capsys, wiki):
    err = _say(capsys, wiki, True)
    assert "Authentication is ON" in err
    assert "needs a sign-in" in err and "need an API key" in err and "local admin key" in err
    # the web UI, CLI, scheduled jobs and cross-wiki calls all send credentials now
    assert "in progress" not in err and "no key yet" not in err
