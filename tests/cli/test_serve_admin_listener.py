# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Serving the public listener and, with enforcement on, the loopback admin listener."""
from __future__ import annotations

import asyncio
import json
import signal
import socket
import threading

import pytest
import uvicorn

from synthadoc.cli import serve as serve_mod
from synthadoc.cli.serve import (_Listeners, _install_stop_handler, _make_listeners,
                                 _prepare_admin_listener, _sync_plugin_config)
from synthadoc.config import AgentConfig, AgentsConfig, AuthConfig, Config, ServerConfig


class Fake:
    """A stand-in for ``uvicorn.Server`` that records what happens."""

    def __init__(self, name, events, *, fail_at_bind=False):
        self.name, self.events, self.fail_at_bind = name, events, fail_at_bind
        self.started = self.should_exit = self.force_exit = False

    async def serve(self):
        if self.fail_at_bind:
            self.events.append(f"{self.name} bind failed")
            raise SystemExit(1)                       # what uvicorn does when the bind fails
        self.started = True
        self.events.append(f"{self.name} started")
        while not self.should_exit:
            await asyncio.sleep(0.005)
        self.events.append(f"{self.name} stopped")


def _run(coro, timeout=5):
    return asyncio.run(asyncio.wait_for(coro, timeout))


def test_the_admin_server_starts_only_after_the_public_one_and_stops_first():
    events = []
    public, admin = Fake("public", events), Fake("admin", events)
    listeners = _Listeners(public, admin)

    async def scenario():
        task = asyncio.ensure_future(listeners.run())
        while not admin.started:
            await asyncio.sleep(0.005)
        listeners.request_stop()
        await task

    _run(scenario())
    assert events == ["public started", "admin started", "admin stopped", "public stopped"]


def test_a_public_bind_failure_ends_the_run_and_never_starts_the_admin_server():
    events = []
    public, admin = Fake("public", events, fail_at_bind=True), Fake("admin", events)
    with pytest.raises(SystemExit) as raised:
        _run(_Listeners(public, admin).run(), timeout=3)         # must not wait for public.started
    assert raised.value.code == 1 and events == ["public bind failed"]


def test_an_admin_bind_failure_stops_the_public_server_and_reports_it():
    events = []
    public, admin = Fake("public", events), Fake("admin", events, fail_at_bind=True)
    with pytest.raises(SystemExit) as raised:
        _run(_Listeners(public, admin).run(), timeout=3)
    assert raised.value.code == 1
    assert events == ["public started", "admin bind failed", "public stopped"]


def test_one_stop_request_stops_every_server_even_from_another_thread():
    events = []
    public, admin = Fake("public", events), Fake("admin", events)
    listeners = _Listeners(public, admin)

    async def scenario():
        task = asyncio.ensure_future(listeners.run())
        while not admin.started:
            await asyncio.sleep(0.005)
        threading.Thread(target=listeners.request_stop).start()
        await task

    _run(scenario())
    assert public.should_exit and admin.should_exit


def test_a_signal_stops_both_servers():
    events = []
    public, admin = Fake("public", events), Fake("admin", events)
    listeners = _Listeners(public, admin)
    wanted = [signal.SIGINT, signal.SIGTERM]
    saved = {sig: signal.getsignal(sig) for sig in wanted}
    try:
        _install_stop_handler(listeners)

        async def scenario():
            task = asyncio.ensure_future(listeners.run())
            while not admin.started:
                await asyncio.sleep(0.005)
            for sig in wanted:                           # call the installed handler directly
                assert callable(signal.getsignal(sig)) and signal.getsignal(sig) is not saved[sig]
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            await task

        _run(scenario())
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
    assert events[-2:] == ["admin stopped", "public stopped"]


# ---------------------------------------------------------------- real uvicorn servers

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _app(counter):
    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    counter["startup"] += 1
                    await send({"type": "lifespan.startup.complete"})
                else:
                    counter["shutdown"] += 1
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
    return app


def _real(app, port, **extra):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical",
                                           log_config=None, **extra))
    server.capture_signals = serve_mod._no_signals
    return server


def test_two_real_servers_start_the_app_once_answer_and_stop_together():
    counter = {"startup": 0, "shutdown": 0}
    app = _app(counter)
    p, a = _free_port(), _free_port()
    public, admin = _real(app, p), _real(app, a, lifespan="off")
    listeners = _Listeners(public, admin)

    async def scenario():
        import httpx
        task = asyncio.ensure_future(listeners.run())
        while not (public.started and admin.started):
            await asyncio.sleep(0.01)
        async with httpx.AsyncClient() as client:
            assert (await client.get(f"http://127.0.0.1:{p}/")).text == "ok"
            assert (await client.get(f"http://127.0.0.1:{a}/")).text == "ok"
        listeners.request_stop()
        await task

    _run(scenario(), timeout=15)
    assert counter == {"startup": 1, "shutdown": 1}               # the lifespan ran once


@pytest.mark.parametrize("busy", ["public", "admin"])
def test_a_real_bind_failure_exits_in_either_order(busy):
    counter = {"startup": 0, "shutdown": 0}
    app = _app(counter)
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    taken, free = holder.getsockname()[1], _free_port()
    public = _real(app, taken if busy == "public" else free)
    admin = _real(app, taken if busy == "admin" else free, lifespan="off")
    try:
        with pytest.raises(SystemExit) as raised:
            _run(_Listeners(public, admin).run(), timeout=10)
        # uvicorn's own exit status for a failed start: not 0, and its value (1 or 3) depends
        # on the version and platform, so only "not success" is the rule.
        assert raised.value.code not in (0, None)
    finally:
        holder.close()
    assert public.should_exit or busy == "public"                 # the healthy one was told to stop


# ---------------------------------------------------------------- startup helpers

def _cfg(enforce, **server):
    return Config(server=ServerConfig(**server), auth=AuthConfig(enforce=enforce),
                  agents=AgentsConfig(default=AgentConfig(provider="anthropic", model="m")))


@pytest.fixture
def home(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    for name in ("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_wiki


def test_enforcement_off_opens_no_second_port_and_makes_no_key(home):
    assert _prepare_admin_listener(_cfg(False), home, mcp_only=False) is None
    listeners = _make_listeners(object(), _cfg(False), 7070)
    assert listeners.admin is None
    import os
    from pathlib import Path
    assert not (Path(os.environ["SYNTHADOC_HOME"]) / "auth").exists()        # no key, no folder


def test_enforcement_on_makes_the_key_logs_its_path_once_and_never_the_value(home, capsys):
    status = _prepare_admin_listener(_cfg(True), home, mcp_only=False)
    out = capsys.readouterr()
    text = out.out + out.err
    assert status.created and str(status.path) in text
    assert status.secret.reveal().decode() not in text
    _prepare_admin_listener(_cfg(True), home, mcp_only=False)
    assert str(status.path) not in (capsys.readouterr().out + capsys.readouterr().err)   # not again


def test_a_stdio_server_makes_no_admin_key(home):
    assert _prepare_admin_listener(_cfg(True), home, mcp_only=True) is None


def test_a_malformed_supplied_key_skips_the_admin_listener_with_an_error_line(home, monkeypatch, capsys):
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "not-a-key")
    assert _prepare_admin_listener(_cfg(True), home, mcp_only=False) is None
    err = capsys.readouterr().err
    assert "Error" in err and "admin" in err.lower() and "not-a-key" not in err


def test_enforcement_on_builds_an_admin_server_on_the_admin_port_without_a_second_lifespan(home):
    app = object()
    listeners = _make_listeners(app, _cfg(True, port=7070), 7070)
    admin_config = listeners.admin.config
    assert (admin_config.host, admin_config.port) == ("127.0.0.1", 17070)
    assert admin_config.lifespan == "off" and listeners.public.config.lifespan == "auto"
    assert listeners.public.config.port == 7070


# ---------------------------------------------------------------- plugin settings

def _plugin(tmp_path, data):
    folder = tmp_path / ".obsidian" / "plugins" / "synthadoc"
    folder.mkdir(parents=True)
    (folder / "data.json").write_text(json.dumps(data), encoding="utf-8")
    return folder / "data.json"


def test_plugin_settings_get_the_admin_url_and_the_key_file_path_only_when_given(tmp_path):
    data_json = _plugin(tmp_path, {"serverUrl": "http://127.0.0.1:7070"})
    _sync_plugin_config(tmp_path, "127.0.0.1", 7070)
    assert set(json.loads(data_json.read_text())) == {"serverUrl"}
    key_file = tmp_path / "home" / "admin-key"
    _sync_plugin_config(tmp_path, "127.0.0.1", 7070, admin_url="http://127.0.0.1:17070", key_file=key_file)
    saved = json.loads(data_json.read_text())
    assert saved["adminUrl"] == "http://127.0.0.1:17070" and saved["keyFile"] == str(key_file)
    _sync_plugin_config(tmp_path, "127.0.0.1", 7070)                 # enforcement off later: left alone
    assert json.loads(data_json.read_text()) == saved


def test_the_registry_records_the_admin_port(monkeypatch):
    from synthadoc.cli import install
    store = {"w": {"path": "p", "port": 7070}}
    monkeypatch.setattr(install, "_read_registry", lambda: store)
    monkeypatch.setattr(install, "_write_registry", lambda r: store.update(r))
    serve_mod._sync_registry_port("w", 7070, admin_port=17070)
    assert store["w"]["admin_port"] == 17070
    serve_mod._sync_registry_port("w", 7070)                         # enforcement off: nothing removed
    assert store["w"]["admin_port"] == 17070


def test_shutdown_uses_the_listener_stop_when_present():
    import types
    from synthadoc.integration import http_server
    stopped = []
    state = types.SimpleNamespace(stop_listeners=lambda: stopped.append(1))
    http_server._request_server_stop(state)
    assert stopped == [1]
    server = types.SimpleNamespace(should_exit=False)
    http_server._request_server_stop(types.SimpleNamespace(uvicorn_server=server))
    assert server.should_exit is True


# ---------------------------------------------------------------- review fixes (William, PR #620)

def _serve_with(cfg, args, *, status=None):
    """Run ``serve`` with everything heavy patched; returns (result, calls recorded)."""
    from contextlib import ExitStack
    from pathlib import Path
    from unittest.mock import MagicMock, patch
    from typer.testing import CliRunner
    from synthadoc.cli.main import app
    calls = {"ports": [], "registry": [], "plugin": [], "listeners": []}
    stack = ExitStack()
    for target, kwargs in [
        ("synthadoc.cli._wiki.resolve_wiki", {"return_value": "."}),
        ("synthadoc.cli.serve.resolve_wiki_path", {"return_value": MagicMock()}),
        ("synthadoc.config.load_config", {"return_value": cfg}),
        ("synthadoc.cli.serve.read_registry_all", {"return_value": {".": {"path": ".", "port": 7070}}}),
        ("synthadoc.cli.serve._check_wiki", {}), ("synthadoc.cli.serve._check_network", {}),
        ("synthadoc.core.logging_config.setup_logging", {}), ("synthadoc.providers._require_env", {}),
        ("synthadoc.integration.http_server.create_app", {"return_value": MagicMock()}),
        ("synthadoc.cli.serve._install_stop_handler", {}), ("synthadoc.cli.serve.asyncio.run", {}),
        ("synthadoc.cli.serve._auth_startup_notice", {}),
        ("synthadoc.cli.serve._prepare_admin_listener", {"return_value": status}),
    ]:
        stack.enter_context(patch(target, **kwargs))
    stack.enter_context(patch("synthadoc.cli.serve._check_port",
                              side_effect=lambda port, host="127.0.0.1", **kw: calls["ports"].append(port)))
    stack.enter_context(patch("synthadoc.cli.serve._sync_registry_port",
                              side_effect=lambda name, port, admin_port=None: calls["registry"].append((port, admin_port))))
    stack.enter_context(patch("synthadoc.cli.serve._sync_plugin_config",
                              side_effect=lambda root, host, port, **kw: calls["plugin"].append(kw)))
    stack.enter_context(patch("synthadoc.cli.serve._make_listeners",
                              side_effect=lambda app_, cfg_, port_, **kw: calls["listeners"].append(
                                  (port_, cfg_.server.effective_admin_port)) or MagicMock()))
    with stack:
        result = CliRunner().invoke(app, ["serve", "-w", ".", "--http-only", *args])
    return result, calls


def _status():
    from pathlib import Path
    from unittest.mock import MagicMock
    return MagicMock(path=Path("/secret-home/auth/w/admin-key"))


def test_the_admin_port_follows_the_port_option():
    result, calls = _serve_with(_cfg(True, port=7070), ["--port", "37099"], status=_status())
    assert result.exit_code == 0, result.output
    assert calls["listeners"] == [(37099, 47099)]                       # public port, admin port
    assert 37099 in calls["ports"] and 47099 in calls["ports"]
    assert calls["registry"] == [(37099, 47099)]
    assert calls["plugin"][0]["admin_url"] == "http://127.0.0.1:47099"


def test_an_explicit_admin_port_stays_but_may_not_equal_the_port_option():
    result, calls = _serve_with(_cfg(True, port=7070, admin_port=18000), ["--port", "37099"], status=_status())
    assert calls["listeners"] == [(37099, 18000)]
    clash, _ = _serve_with(_cfg(True, port=7070, admin_port=18000), ["--port", "18000"], status=_status())
    assert clash.exit_code != 0 and "admin_port" in clash.output


def test_the_port_in_use_hint_for_the_admin_port_says_to_set_admin_port(capsys):
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    port = holder.getsockname()[1]
    try:
        for admin in (True, False):
            with pytest.raises((SystemExit, Exception)):
                serve_mod._check_port(port, "127.0.0.1", admin=admin)
            text = capsys.readouterr()
            text = text.out + text.err
            if admin:
                assert "admin_port" in text and "--port" not in text
            else:
                assert "--port" in text and "admin_port" not in text
    finally:
        holder.close()


def test_a_port_option_that_leaves_no_room_for_the_admin_port_is_a_clear_error_not_an_overflow():
    result, calls = _serve_with(_cfg(True, port=7070), ["--port", "60000"], status=_status())
    assert result.exit_code != 0
    assert "admin_port" in result.output and "between 1024 and 65535" in result.output
    assert not isinstance(result.exception, OverflowError) and calls["listeners"] == []
    # an explicit admin_port makes the same --port fine, and enforcement off never needs the check
    ok, _ = _serve_with(_cfg(True, port=7070, admin_port=61000), ["--port", "60000"], status=_status())
    assert ok.exit_code == 0, ok.output
    off, _ = _serve_with(_cfg(False, port=7070), ["--port", "60000"])
    assert off.exit_code == 0, off.output


def test_the_admin_marker_is_written_once_the_admin_server_is_up_and_removed_after_it_stops(tmp_path):
    import os
    events, marker = [], tmp_path / "admin.pid"
    public, admin = Fake("public", events), Fake("admin", events)
    listeners = _Listeners(public, admin, marker=marker)
    seen = {}

    async def scenario():
        task = asyncio.ensure_future(listeners.run())
        while not admin.started:
            await asyncio.sleep(0.005)
        for _ in range(200):
            if marker.exists():
                break
            await asyncio.sleep(0.005)
        seen["pid"] = marker.read_text().strip()
        listeners.request_stop()
        await task

    _run(scenario())
    assert seen["pid"] == str(os.getpid()) and not marker.exists()


def test_no_marker_when_the_admin_server_fails_to_bind_or_there_is_none(tmp_path):
    marker = tmp_path / "admin.pid"
    events = []
    with pytest.raises(SystemExit):
        _run(_Listeners(Fake("public", events), Fake("admin", events, fail_at_bind=True),
                        marker=marker).run(), timeout=3)
    assert not marker.exists()

    async def only_public():
        listeners = _Listeners(Fake("public", events), None, marker=marker)
        task = asyncio.ensure_future(listeners.run())
        await asyncio.sleep(0.05)
        listeners.request_stop()
        await task

    _run(only_public())
    assert not marker.exists()


# ------------------------------- turning enforcement off takes serve's plugin settings away

def _written(tmp_path, **extra):
    data = {"serverUrl": "http://127.0.0.1:7070", "adminUrl": "http://127.0.0.1:17070",
            "keyFile": str(tmp_path / "home" / "auth" / "id" / "admin-key"), **extra}
    return _plugin(tmp_path, data)


def test_enforcement_off_removes_the_admin_url_and_the_admin_key_file_and_keeps_the_rest(tmp_path):
    from synthadoc.cli.serve import _sync_plugin
    data_json = _written(tmp_path, someSetting=1)
    _sync_plugin(tmp_path, _cfg(False), 7070, None)
    assert json.loads(data_json.read_text()) == {"serverUrl": "http://127.0.0.1:7070", "someSetting": 1}


def test_enforcement_off_keeps_a_key_file_the_user_chose_themselves(tmp_path):
    from synthadoc.cli.serve import _sync_plugin
    data_json = _written(tmp_path)
    mine = json.loads(data_json.read_text())
    mine["keyFile"] = str(tmp_path / "my-api-key.txt")
    data_json.write_text(json.dumps(mine))
    _sync_plugin(tmp_path, _cfg(False), 7070, None)
    saved = json.loads(data_json.read_text())
    assert "adminUrl" not in saved and saved["keyFile"] == str(tmp_path / "my-api-key.txt")


def test_enforcement_on_without_an_admin_listener_leaves_the_settings_alone(tmp_path):
    from synthadoc.cli.serve import _sync_plugin
    data_json = _written(tmp_path)
    before = json.loads(data_json.read_text())
    _sync_plugin(tmp_path, _cfg(True), 7070, None)
    assert json.loads(data_json.read_text()) == before


def test_enforcement_on_with_an_admin_listener_writes_both(tmp_path):
    from synthadoc.auth.admin_key import AdminKeyStatus
    from synthadoc.cli.serve import _sync_plugin
    data_json = _plugin(tmp_path, {"serverUrl": "http://127.0.0.1:7070"})
    key = tmp_path / "home" / "admin-key"
    _sync_plugin(tmp_path, _cfg(True), 7070, AdminKeyStatus(key, True))
    saved = json.loads(data_json.read_text())
    assert saved["adminUrl"] == "http://127.0.0.1:17070" and saved["keyFile"] == str(key)


def test_a_missing_plugin_or_a_broken_data_file_never_blocks_startup(tmp_path):
    from synthadoc.cli.serve import _sync_plugin
    _sync_plugin(tmp_path, _cfg(False), 7070, None)               # no plugin installed
    data_json = _plugin(tmp_path, {})
    data_json.write_text("{ not json")
    _sync_plugin(tmp_path, _cfg(False), 7070, None)
