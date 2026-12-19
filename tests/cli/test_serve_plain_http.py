# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""With enforcement on, plain HTTP beyond loopback is refused unless the operator opts out."""
from __future__ import annotations

import pytest
import typer

from synthadoc.cli.serve import _auth_startup_notice, plain_http_refusal
from synthadoc.config import AgentConfig, AgentsConfig, AuthConfig, Config, ServerConfig


def _cfg(enforce=True, host="127.0.0.1", admin_host="127.0.0.1", allow=False):
    return Config(agents=AgentsConfig(default=AgentConfig(provider="gemini", model="m")),
                  server=ServerConfig(host=host, admin_host=admin_host, allow_plain_http=allow),
                  auth=AuthConfig(enforce=enforce))


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "wiki.lan"])
def test_a_bind_beyond_loopback_is_refused_with_enforcement_on(host):
    text = plain_http_refusal(_cfg(host=host))
    assert text and "allow_plain_http" in text and "SYNTHADOC_ALLOW_PLAIN_HTTP" in text
    assert "loopback" in text and "TLS" in text


def test_a_non_loopback_admin_host_is_refused_too():
    text = plain_http_refusal(_cfg(admin_host="0.0.0.0"))
    assert text and "0.0.0.0" in text


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "[::1]"])
def test_loopback_is_fine(host):
    assert plain_http_refusal(_cfg(host=host, admin_host=host)) is None


def test_enforcement_off_never_refuses():
    assert plain_http_refusal(_cfg(enforce=False, host="0.0.0.0")) is None


def test_the_opt_out_allows_it():
    assert plain_http_refusal(_cfg(host="0.0.0.0", allow=True)) is None


def _tls_cfg(**kw):
    cfg = _cfg(**kw)
    cfg.server.tls_cert, cfg.server.tls_key = "/certs/a.pem", "/certs/a.key"
    return cfg


def test_tls_satisfies_the_refusal_for_a_wide_public_bind():
    assert plain_http_refusal(_tls_cfg(host="0.0.0.0")) is None


def test_tls_does_not_excuse_a_wide_admin_host():
    text = plain_http_refusal(_tls_cfg(host="0.0.0.0", admin_host="0.0.0.0"))
    assert text and "0.0.0.0" in text


def test_startup_exits_with_the_error_and_names_no_secret(capsys, tmp_path):
    with pytest.raises(typer.Exit) as raised:
        _auth_startup_notice(_cfg(host="0.0.0.0"), tmp_path, "w", False)
    assert raised.value.exit_code == 1
    err = capsys.readouterr().err
    assert err.startswith("Error:") and "allow_plain_http" in err


def test_the_opt_out_starts_with_a_loud_warning(capsys, tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    _auth_startup_notice(_cfg(host="0.0.0.0", allow=True), tmp_wiki, "w", False)
    err = capsys.readouterr().err
    assert "WARNING" in err and "plain HTTP" in err and "allow_plain_http" in err


def test_a_stdio_server_is_never_refused(capsys, tmp_path):
    _auth_startup_notice(_cfg(host="0.0.0.0"), tmp_path, "w", True)
    assert "Error" not in capsys.readouterr().err


def _patched(cfg):
    from unittest.mock import MagicMock, patch
    from contextlib import ExitStack
    stack = ExitStack()
    for target, kwargs in [
        ("synthadoc.cli._wiki.resolve_wiki", {"return_value": "."}),
        ("synthadoc.cli.serve.resolve_wiki_path", {"return_value": MagicMock()}),
        ("synthadoc.config.load_config", {"return_value": cfg}),
        ("synthadoc.cli.serve.read_registry_all", {"return_value": {".": {"path": ".", "port": 7070}}}),
        ("synthadoc.cli.serve._check_wiki", {}), ("synthadoc.cli.serve._check_port", {}),
        ("synthadoc.cli.serve._check_network", {}), ("synthadoc.cli.serve._sync_registry_port", {}),
        ("synthadoc.cli.serve._sync_plugin_config", {}),
        ("synthadoc.cli.serve._prepare_admin_listener", {"return_value": None}),
        ("synthadoc.core.logging_config.setup_logging", {}), ("synthadoc.providers._require_env", {}),
        ("synthadoc.integration.http_server.create_app", {"return_value": MagicMock()}),
        ("synthadoc.cli.serve._make_listeners", {}), ("synthadoc.cli.serve._install_stop_handler", {}),
        ("synthadoc.cli.serve.asyncio.run", {}),
    ]:
        stack.enter_context(patch(target, **kwargs))
    return stack


def test_the_host_option_cannot_get_around_the_refusal():
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    with _patched(_cfg(enforce=True)):
        refused = CliRunner().invoke(app, ["serve", "-w", ".", "--host", "0.0.0.0", "--http-only"])
    assert refused.exit_code == 1 and "allow_plain_http" in refused.output
    with _patched(_cfg(enforce=True, allow=True)):
        allowed = CliRunner().invoke(app, ["serve", "-w", ".", "--host", "0.0.0.0", "--http-only"])
    assert allowed.exit_code == 0 and "WARNING" in allowed.output


def test_serving_all_passes_the_host_to_each_wiki_which_applies_the_rule_itself():
    from unittest.mock import patch
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    registry = {"finance": {"port": 7070, "path": "/wikis/finance"}}
    with patch("synthadoc.cli.serve.read_registry_all", return_value=registry),          patch("synthadoc.cli._wiki.probe_port", return_value=False),          patch("synthadoc.cli.serve._wait_for_health", return_value=True),          patch("synthadoc.cli.serve.system_memory_mb", return_value=(64000.0, 8000.0)),          patch("synthadoc.cli.serve.process_memory_mb", return_value=300.0),          patch("synthadoc.cli.serve._spawn_background_for_path", return_value=(4242, 7070)) as spawn:
        CliRunner().invoke(app, ["serve", "--all", "--background", "--host", "0.0.0.0"])
    extra = spawn.call_args.args[2]
    assert extra[extra.index("--host") + 1] == "0.0.0.0"          # each child checks its own config
