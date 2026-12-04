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
