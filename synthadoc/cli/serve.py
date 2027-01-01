# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
import sys
import time
import subprocess
from pathlib import Path
from typing import Optional

import typer

from synthadoc.cli.main import app
from synthadoc.cli._wiki import (
    resolve_wiki_path, read_registry_all, _raise_wiki_not_registered,
)
from synthadoc import errors as E
from synthadoc.cli._ownership import not_writable_hint
from synthadoc.cli._memory import (
    DEFAULT_WIKI_ESTIMATE_MB, MemoryGate, format_memory_display, format_memory_size,
    parse_memory_size,
    process_memory_mb, suggest_budget_mb, system_memory_mb,
)
from synthadoc.config import Provider

# Internal env var set on the detached child to suppress duplicate banner output.
_NO_BANNER_ENV = "_SYNTHADOC_NO_BANNER"

_PROVIDER_HOSTS = {
    Provider.ANTHROPIC: ("api.anthropic.com", 443),
    Provider.OPENAI:    ("api.openai.com", 443),
    Provider.GEMINI:    ("generativelanguage.googleapis.com", 443),
    Provider.GROQ:      ("api.groq.com", 443),
}

# Loopback addresses — the Obsidian plugin always connects via 127.0.0.1 for these.
_LOOPBACK_ADDRS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
# "All interfaces" binds — plugin still reaches the server via 127.0.0.1 locally.
_ANY_IFACE_ADDRS: frozenset[str] = frozenset({"0.0.0.0", "::"})


def _plugin_url(host: str, port: int) -> str:
    """Return the URL the Obsidian plugin should use to reach the server.

    When the server binds to a loopback or any-interface address, the plugin
    always runs on the same machine, so 127.0.0.1 works.  When bound to a
    specific external address, use that address directly so remote vaults
    can connect.
    """
    if host in _LOOPBACK_ADDRS or host in _ANY_IFACE_ADDRS:
        return f"http://127.0.0.1:{port}"
    return f"http://{host}:{port}"


def _admin_plugin_url(host: str, port: int) -> str:
    """The plugin's admin URL. The admin listener is bound to exactly ``admin_host``, so an
    IPv6 loopback is not rewritten to 127.0.0.1, where nothing would be listening."""
    return f"http://[::1]:{port}" if host == "::1" else _plugin_url(host, port)


def _sync_plugin_config(wiki_root: Path, host: str, port: int, *,
                        admin_url: Optional[str] = None,
                        key_file: Optional[Path] = None,
                        drop_admin: bool = False) -> None:
    """Update the Obsidian plugin data.json if its serverUrl differs from the served address.

    Called at startup so that manual config.toml edits are automatically
    reflected in the plugin — the user only needs to reload Obsidian.
    Silently no-ops if the plugin is not installed in this vault.

    With enforcement on, ``admin_url`` and ``key_file`` (a **path**; the key itself is never
    written to the vault) tell the plugin where the admin listener and its key are. They are
    left alone when not given. With ``drop_admin`` (enforcement is off) what an earlier run
    wrote is removed: the plugin prefers ``adminUrl``, and that port no longer exists, so
    leaving it would stop the plugin connecting. A ``keyFile`` is removed only if it is the
    wiki's ``admin-key``; one the user chose themselves stays.
    """
    import json
    data_json = wiki_root / ".obsidian" / "plugins" / "synthadoc" / "data.json"
    if not data_json.exists():
        return
    try:
        data = json.loads(data_json.read_text(encoding="utf-8"))
        expected_url = _plugin_url(host, port)
        if data.get("serverUrl") != expected_url:
            old_url = data.get("serverUrl", "(none)")
            data["serverUrl"] = expected_url
            data_json.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")
            typer.echo(
                f"Notice: plugin server URL updated {old_url!r} → {expected_url!r}.\n"
                f"Reload Obsidian (Cmd+R / Ctrl+R) if it is already open."
            )
        if admin_url is not None and key_file is not None:
            wanted = {"adminUrl": admin_url, "keyFile": str(key_file)}
            if any(data.get(k) != v for k, v in wanted.items()):
                data.update(wanted)
                data_json.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")
        elif drop_admin:
            stale = [k for k in ("adminUrl", "keyFile") if k in data and (
                k == "adminUrl" or Path(str(data[k])).name == "admin-key")]
            if stale:
                for k in stale:
                    del data[k]
                data_json.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")
    except Exception:
        pass  # never block startup due to a plugin config issue


def _sync_plugin(wiki_root: Path, cfg, port: int, admin_status) -> None:
    """Tell the plugin where the server is: the admin listener and its key file with enforcement
    on, and nothing of them with enforcement off."""
    if admin_status is not None and admin_status.path is not None:
        _sync_plugin_config(
            wiki_root, cfg.server.host, port,
            admin_url=_admin_plugin_url(cfg.server.admin_host, cfg.server.effective_admin_port),
            key_file=admin_status.path)
    else:
        _sync_plugin_config(wiki_root, cfg.server.host, port, drop_admin=not cfg.auth.enforce)


def _sync_registry_port(wiki_name: str, port: int, admin_port: Optional[int] = None) -> None:
    """Update the registry port for a wiki when it differs (e.g. config.toml edited manually).
    With ``admin_port`` the admin listener's port is recorded too, so other servers keep
    URL fetches away from it; an earlier value is never removed."""
    from synthadoc.cli.install import _read_registry, _write_registry
    try:
        registry = _read_registry()
        entry = registry.get(wiki_name)
        if entry is not None:
            changed = False
            if entry.get("port") != port:
                entry["port"] = port
                changed = True
            if admin_port is not None and entry.get("admin_port") != admin_port:
                entry["admin_port"] = admin_port
                changed = True
            if changed:
                _write_registry(registry)
    except Exception:
        pass


# ------------------------------------------------------------------ the two listeners

@contextlib.contextmanager
def _no_signals():
    """uvicorn's ``Server.serve()`` installs its own SIGINT/SIGTERM handlers, and with two
    servers in one process the second would replace the first's. One handler for all of them
    is installed by ``_install_stop_handler`` instead."""
    yield


def _make_server(config):
    import uvicorn
    server = uvicorn.Server(config)
    server.capture_signals = _no_signals
    return server


class _Listeners:
    """The public server and, with enforcement on, the loopback admin server.

    The admin server starts only after the public one is up (it shares the app, whose
    startup the public server runs) and stops first, so it never answers before the app is
    ready or after it is torn down. A failed bind raises ``SystemExit`` inside uvicorn; it is
    turned into a clean result here, the other server is stopped, and the first failure is
    the one reported.
    """

    def __init__(self, public, admin=None) -> None:
        self.public, self.admin = public, admin
        self._loop = None
        self._stop_requests = 0

    def request_stop(self) -> None:
        """Safe from a signal handler or another thread; a second call forces."""
        loop = self._loop
        if loop is None or loop.is_closed():
            self._begin_stop()
        else:
            loop.call_soon_threadsafe(self._begin_stop)

    def _begin_stop(self) -> None:
        self._stop_requests += 1
        first = self.admin if self.admin is not None else self.public
        first.should_exit = True                    # the public one follows once admin ended
        if self._stop_requests > 1:                 # a second Ctrl-C: do not wait for requests
            for server in (self.admin, self.public):
                if server is not None:
                    server.force_exit = True
                    server.should_exit = True

    async def _serve(self, server) -> None:
        try:
            await server.serve()
        except SystemExit as exc:                   # a bind failure (uvicorn logged it)
            raise _ListenerFailed(exc.code if isinstance(exc.code, int) else 1) from None

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        public_task = asyncio.ensure_future(self._serve(self.public))
        admin_task = None
        failure: Optional[_ListenerFailed] = None
        try:
            while not self.public.started and not public_task.done():
                await asyncio.sleep(0.01)
            if not public_task.done() and self.admin is not None:
                admin_task = asyncio.ensure_future(self._serve(self.admin))
            waiting = {t for t in (public_task, admin_task) if t is not None}
            done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is not None and failure is None:
                    failure = task.exception()
        finally:
            if admin_task is not None:              # admin first, then the app underneath it
                self.admin.should_exit = True
                await asyncio.gather(admin_task, return_exceptions=True)
            self.public.should_exit = True
            await asyncio.gather(public_task, return_exceptions=True)
        if failure is None:
            for task in (public_task, admin_task):
                if task is not None and task.done() and not task.cancelled() \
                        and task.exception() is not None:
                    failure = task.exception()
        if isinstance(failure, _ListenerFailed):
            raise SystemExit(failure.code)
        if failure is not None:
            raise failure


class _ListenerFailed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _install_stop_handler(listeners: "_Listeners") -> None:
    """One handler for Ctrl-C, ``docker stop`` and (Windows) Ctrl-Break, for every server."""
    names = ["SIGINT", "SIGTERM"] + (["SIGBREAK"] if sys.platform == "win32" else [])

    def handle(signum, frame):
        listeners.request_stop()

    for name in names:
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handle)
        except (ValueError, OSError):               # not the main thread
            pass


def _prepare_admin_listener(cfg, root: Path, *, mcp_only: bool):
    """The admin key status when the admin listener is wanted, else ``None``.

    Wanted: enforcement on and an HTTP server (stdio has no HTTP surface). The key is made
    here, owner-only and outside the wiki, on the first start; its **path** is printed once
    when made, never its value. A key that cannot be used skips only the admin listener.
    """
    if not cfg.auth.enforce or mcp_only:
        return None
    from synthadoc.auth.admin_key import ensure_admin_key
    from synthadoc.security.secret_store import SecretStoreError
    try:
        status = ensure_admin_key(root)
    except SecretStoreError as exc:
        typer.echo(f"Error: the admin listener is not started: {exc.public_message} "
                   f"{exc.hint}".rstrip(), err=True)
        return None
    if status.created and status.path is not None:
        typer.echo(f"Notice: local admin key created at {status.path}", err=True)
    return status


def _make_listeners(http_app, cfg, port: int, *, admin_wanted: Optional[bool] = None) -> "_Listeners":
    """The servers for *http_app*: the public one, and the admin one when wanted (default:
    enforcement on). Both run the same app; each request is marked with its listener."""
    import uvicorn
    from synthadoc.integration.listeners import ListenerMark
    # ``proxy_headers=False``: uvicorn would otherwise rewrite the client address (and scheme)
    # from X-Forwarded-* for any 127.0.0.1 peer whatever the Host, or for any peer when
    # FORWARDED_ALLOW_IPS is set. ``client_address`` and ``request_is_https`` are the only judges.
    # Built-in HTTPS is for the public listener only; the admin one stays plain loopback HTTP.
    # uvicorn's context already refuses anything below TLS 1.2 and we replace its weak default
    # cipher list (both pinned by tests).
    from synthadoc.auth.tls import SERVER_CIPHERS
    tls = ({"ssl_certfile": cfg.server.tls_cert, "ssl_keyfile": cfg.server.tls_key,
            "ssl_ciphers": SERVER_CIPHERS} if cfg.server.tls_cert else {})
    public = _make_server(uvicorn.Config(ListenerMark(http_app, "public"), host=cfg.server.host,
                                         port=port, log_level="warning", log_config=None,
                                         proxy_headers=False, **tls))
    wanted = cfg.auth.enforce if admin_wanted is None else admin_wanted
    admin = None
    if wanted:
        admin = _make_server(uvicorn.Config(
            ListenerMark(http_app, "admin"), host=cfg.server.admin_host,
            port=cfg.server.effective_admin_port, lifespan="off",   # the app starts once
            log_level="warning", log_config=None, proxy_headers=False))
    return _Listeners(public, admin)


def _check_port(port: int, host: str = "127.0.0.1", *, admin: bool = False) -> None:
    """Fail early if the port is already bound by another process on the target host.
    ``admin`` names the admin listener's port, whose fix is a setting, not ``--port``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform == "win32":
            # SO_REUSEADDR on Windows lets any socket bind to an occupied port —
            # the opposite of what we want here.  SO_EXCLUSIVEADDRUSE correctly
            # fails the bind if anything else already holds the port.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # On POSIX, SO_REUSEADDR lets the check succeed on a TIME_WAIT port
            # (so a quick restart doesn't false-alarm) while still failing when
            # the port is actively held in LISTEN state by another process.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            if admin:
                E.cli_error(
                    E.SRV_PORT_IN_USE,
                    f"Admin port {port} is already in use.",
                    f"  Option 1 — Stop the existing process and retry.\n"
                    f"  Option 2 — Set a different admin port in the wiki's config.toml:\n"
                    f"               [server]\n"
                    f"               admin_port = {port + 1}\n"
                    f"             (the public port is a separate setting)",
                )
            E.cli_error(
                E.SRV_PORT_IN_USE,
                f"Port {port} is already in use.",
                f"  Option 1 — Stop the existing process and retry.\n"
                f"  Option 2 — Use a different port:\n"
                f"               synthadoc serve -w <wiki> --port {port + 1}\n"
                f"             (update the Server URL in the Obsidian plugin settings to match)",
            )


def _check_wiki(root: Path, wiki_arg: str = "") -> None:
    """Fail early if the wiki directory is missing or incomplete."""
    if not root.exists():
        name = wiki_arg or root.name
        E.cli_error(
            E.WIKI_NOT_FOUND,
            f"Wiki directory not found: {root}",
            f"Run 'synthadoc install {name} --target <dir>' to create it,\n"
            f"or check that the --wiki name matches a registered wiki.",
        )
    wiki_dir = root / "wiki"
    if not wiki_dir.is_dir():
        E.cli_error(
            E.WIKI_INVALID,
            f"{root} does not look like a synthadoc wiki (missing wiki/ subfolder).",
            "If this is a new wiki, run 'synthadoc install' to set it up properly.",
        )
    if not os.access(wiki_dir, os.W_OK):
        E.cli_error(
            E.WIKI_NOT_WRITABLE,
            f"Wiki directory is not writable: {wiki_dir}",
            not_writable_hint(wiki_dir),
        )


def _check_network(provider: str) -> None:
    """Warn (don't block) if the provider API host is unreachable."""
    target = _PROVIDER_HOSTS.get(provider) # type: ignore
    if not target:
        return  # ollama or unknown — skip
    host, port = target
    try:
        with socket.create_connection((host, port), timeout=3):
            pass
    except OSError:
        typer.echo(
            f"Warning: cannot reach {host}:{port} — network may be unavailable or blocked.\n"
            f"The server will start, but ingest and query jobs will fail until connectivity\n"
            f"is restored. If you use a proxy, ensure it is configured in your environment.\n",
            err=True,
        )


def _is_loopback_bind(host: str) -> bool:
    return host.strip("[]").lower() in _LOOPBACK_ADDRS


def plain_http_refusal(cfg) -> Optional[str]:
    """Why this server must not start, or ``None``.

    With enforcement on, keys, passwords and session cookies would cross the network
    readable if the server listens beyond loopback over plain HTTP. The operator can accept
    that on purpose (``[server] allow_plain_http`` / ``SYNTHADOC_ALLOW_PLAIN_HTTP``): a lab,
    or Docker with a published loopback port, where the bind inside the container must be
    ``0.0.0.0``. The admin listener's bind counts too.
    """
    if not cfg.auth.enforce or cfg.server.allow_plain_http:
        return None
    # With built-in HTTPS the public bind is encrypted; only the admin listener can be plain.
    hosts = (cfg.server.admin_host,) if cfg.server.tls_cert else (cfg.server.host, cfg.server.admin_host)
    wide = [h for h in hosts if not _is_loopback_bind(h)]
    if not wide:
        return None
    return (
        f"authentication is on, but the server would listen on {', '.join(sorted(set(wide)))} "
        "over plain HTTP, so keys, passwords and sessions would cross the network readable.\n"
        "  Either bind to a loopback address and put a TLS proxy in front (list its name in "
        "[server] allowed_hosts),\n"
        "  or accept plain HTTP on purpose with [server] allow_plain_http = true "
        "(or SYNTHADOC_ALLOW_PLAIN_HTTP=1), for example in Docker behind a published loopback port.")


def _auth_startup_notice(cfg, root: Path, wiki: str, mcp_only: bool) -> None:
    """What the operator should know about who can reach this server. Writes to stderr only:
    in MCP stdio mode stdout carries the protocol."""
    enforce = cfg.auth.enforce and not mcp_only       # stdio has no HTTP surface to protect
    tls_on = bool(cfg.server.tls_cert) and not mcp_only
    if tls_on:
        from synthadoc.auth import tls as _tls
        try:
            _tls.check_tls(cfg)
        except _tls.TlsError as exc:
            E.cli_error(E.CFG_INVALID_TLS, exc.message, exc.hint)
        # The expiry warning comes from the daily watch, which runs once as the server starts.
    refusal = plain_http_refusal(cfg) if enforce else None
    if refusal is not None:
        typer.echo(f"Error: {refusal}", err=True)
        raise typer.Exit(1)
    plain_hosts = (cfg.server.admin_host,) if tls_on else (cfg.server.host, cfg.server.admin_host)
    if enforce and cfg.server.allow_plain_http and not all(_is_loopback_bind(h) for h in plain_hosts):
        typer.echo(
            "WARNING: plain HTTP beyond loopback is allowed ([server] allow_plain_http).\n"
            "  Keys, passwords and session cookies cross the network readable. Use this only in a\n"
            "  lab, or in Docker behind a published loopback port; otherwise put a TLS proxy in front.",
            err=True)
    # With the opt-out the loud warning above already says it; do not say it twice.
    if (cfg.server.host not in _LOOPBACK_ADDRS and not tls_on
            and not (enforce and cfg.server.allow_plain_http)):
        advice = (
            "The connection is plain HTTP, so API keys cross the network readable. Put a TLS\n"
            "proxy in front before exposing it."
            if enforce else
            "Sign-in is off ([auth] enforce), so anyone who can reach this port can use the\n"
            "wiki. Turn it on (docs/auth-handbook.md) or restrict access by firewall."
        )
        typer.echo(
            f"Warning: binding to {cfg.server.host!r} — server reachable from the network.\n"
            f"{advice}",
            err=True,
        )
    if not enforce:
        return

    from synthadoc.auth.authenticator import ApiKeyAuthenticator
    from synthadoc.auth.store import AuthStoreError
    from synthadoc.security.paths import SecretPathError

    try:
        counter = ApiKeyAuthenticator(root)
        active = counter.active_key_count() + counter.active_user_count()
    except SecretPathError as exc:
        typer.echo(f"Error: {exc.public_message} {exc.hint}".rstrip(), err=True)
        raise typer.Exit(1) from None
    except AuthStoreError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None

    typer.echo(
        "Authentication is ON for this wiki: the web UI needs a sign-in, and scripts and remote\n"
        "clients need an API key. The CLI on this machine uses the local admin key.",
        err=True,
    )
    if cfg.server.allow_external_paths:
        typer.echo(
            "Warning: [server] allow_external_paths is on, so a key with the write scope can\n"
            "ingest, and then read, any supported file this server can read.",
            err=True,
        )
    if not active:
        # Names a command hidden from --help on purpose: only someone who turned
        # enforcement on sees this, and they need it.
        target = f'"{wiki}"' if " " in wiki else wiki
        typer.echo(
            "Warning: no active API key and no enabled user, so every request will be refused.\n"
            "Create one:\n"
            f"  synthadoc key create --name <name> --role admin -w {target}\n"
            f"  synthadoc user add --name <name> --role admin -w {target}",
            err=True,
        )


def _check_api_key(cfg, agent_name: str = "ingest") -> None:
    """Fail early with a clean message if the configured provider is unusable.

    Delegates to make_provider itself (discarding the constructed provider)
    rather than maintaining a parallel if/elif list of providers that need a
    key. That list previously covered only anthropic/openai/gemini/groq and
    silently missed minimax/deepseek/kimi/qwen — misconfiguring one of those
    let the server start successfully, with the error only ever surfacing
    later from a real query instead of at startup like every other provider.

    Every provider's __init__ only constructs a local SDK client object (no
    network calls) except the CLI-based ones (claude-code, opencode), which
    check the binary is on PATH and raise EnvironmentError if not — also a
    known, actionable, startup-time problem, so it's caught here too rather
    than left to surface mid-query.

    MissingApiKeyError/EnvironmentError's own messages already carry the
    error code and a fix — it's the whole reason this check exists, so they
    must reach the user as plain text, not as an unhandled exception with a
    Rich traceback box on top of it.
    """
    from synthadoc.providers import make_provider
    try:
        make_provider(agent_name, cfg)
    except (E.MissingApiKeyError, EnvironmentError) as exc:
        typer.echo(f"\n{exc}\n", err=True)
        raise typer.Exit(1)


def _spawn_background(wiki_root: Path, effective_port: int, log_path: Path,
                       banner_kwargs: dict | None = None,
                       server_args: list[str] | None = None,
                       quiet: bool = False) -> int:
    """Detach the server as a background process and return its PID.

    ``server_args`` is the argument list for the child (everything after the
    program name). By default the parent's own arguments are forwarded minus
    --background, which is right for ``serve -w X --background``. ``serve --all``
    MUST pass explicit args: forwarding its own ``--all`` would make every child
    re-run ``--all`` and spawn children of its own without end.
    """
    if server_args is None:
        server_args = [a for a in sys.argv[1:] if a not in ("--background", "-b")]

    shared_env = {**os.environ, _NO_BANNER_ENV: "1"}
    if sys.platform == "win32":
        # pythonw.exe runs Python with no console window at all — the child
        # process has zero console association, so the parent's CMD/PowerShell
        # window returns to the prompt as soon as the parent exits.
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        interpreter = str(pythonw) if pythonw.exists() else sys.executable
        cmd = [interpreter, "-m", "synthadoc"] + server_args
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=shared_env,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        )
    else:
        cmd = [sys.argv[0]] + server_args
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=shared_env,
            start_new_session=True,
        )

    # Persist PID so the user (or a stop command) can terminate the server.
    pid_path = wiki_root / ".synthadoc" / "server.pid"
    pid_path.write_text(str(proc.pid), encoding="utf-8")

    if banner_kwargs is not None:
        from synthadoc.cli.logo import print_banner
        print_banner(**banner_kwargs, pid=proc.pid)

    # Brief pause — detect immediate crashes before telling the user it worked.
    time.sleep(1.5)
    if proc.poll() is not None:
        E.cli_error(
            E.SRV_BG_CRASH,
            f"Background server exited immediately (code {proc.returncode}).",
            f"Check logs: {log_path}",
        )

    if not quiet:
        typer.echo(
            f"\nServer running in background\n"
            f"  PID   {proc.pid}\n"
            f"  Port  {effective_port}\n"
            f"  Logs  {log_path}\n"
            f"\nTo stop: kill {proc.pid}"
            + (f"  (or: taskkill /PID {proc.pid} /F)" if sys.platform == "win32" else "")
        )
    return proc.pid


def _spawn_background_for_path(
    wiki_path: Path,
    wiki_name: str,
    extra_args: list[str] | None = None,
    quiet: bool = False,
) -> tuple[int, int] | None:
    """Start one wiki's server in the background. Used by --all.

    The child runs ``serve -w <wiki>`` (plus any forwarded --provider/--host/-v),
    never ``--all``. Returns ``(pid, port)``, or ``None`` if the config is invalid.
    """
    from synthadoc.config import load_config
    try:
        cfg = load_config(project_config=wiki_path / ".synthadoc" / "config.toml")
    except Exception as exc:
        typer.echo(f"  {wiki_name}: config error — {exc}", err=True)
        return None
    port = cfg.server.port
    log_path = wiki_path / ".synthadoc" / "logs" / "synthadoc.log"
    child_args = ["serve", "-w", wiki_name] + list(extra_args or [])
    pid = _spawn_background(wiki_path, port, log_path, server_args=child_args, quiet=quiet)
    return pid, port


def _wiki_domain(wiki_path: Path) -> str:
    """The wiki's ``[wiki] domain`` from its config.toml, or ``-`` if unreadable."""
    try:
        from synthadoc.config import load_config
        return load_config(project_config=wiki_path / ".synthadoc" / "config.toml").wiki.domain
    except Exception:
        return "-"


_HEALTH_WAIT_SECONDS = 60.0


def _entry_tls(entry: dict) -> Optional[bool]:
    """Whether a registry entry's wiki serves TLS (``None`` when its config cannot be read)."""
    from synthadoc.cli._local import wiki_uses_tls
    return wiki_uses_tls(Path(entry["path"])) if entry.get("path") else None


def _wait_for_health(port: int, timeout: float = _HEALTH_WAIT_SECONDS,
                     tls: Optional[bool] = None) -> bool:
    """Poll the server's /health until it answers or ``timeout`` elapses."""
    from synthadoc.cli._wiki import probe_port
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe_port(port, tls=tls):
            return True
        time.sleep(1.0)
    return False


def _serve_all(
    max_memory: str | None,
    provider_override: str | None,
    host: str | None,
    verbose: bool,
) -> None:
    """Start every registered wiki in the background, one at a time, within a memory limit.

    Wikis are started sequentially. After each one is healthy its real memory use
    is measured, and the next is only started if it still fits:
      * default: the machine as a whole stays under ~60% of physical memory;
      * ``--max-memory``: the wikis started here use at most that much in total.
    The first wiki is always started. Wikis that do not fit are listed with the
    exact command to start them.
    """
    from synthadoc.cli._wiki import probe_port as _probe_port

    # Validate the flag before anything is started.
    budget_mb: float | None = None
    if max_memory is not None:
        try:
            budget_mb = parse_memory_size(max_memory)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--max-memory")

    extra_args: list[str] = []
    if provider_override:
        extra_args += ["--provider", provider_override]
    if host:
        extra_args += ["--host", host]
    if verbose:
        extra_args += ["--verbose"]

    registry = read_registry_all()
    already_running = {
        n for n, e in registry.items() if e.get("port") and _probe_port(
            e["port"], tls=_entry_tls(e))
    }

    # Memory is only read when something has to be started: if every wiki is
    # already running there is nothing to limit, and an unreadable memory source
    # must not make `serve --all` fail.
    gate: MemoryGate | None = None
    if len(already_running) < len(registry):
        snapshot = system_memory_mb()
        if snapshot is None:
            if budget_mb is None:
                E.cli_error(
                    E.SRV_MEMORY_UNREADABLE,
                    "Cannot read this machine's memory use, so --all cannot limit how many wikis start.",
                    "Pass an explicit limit, for example: synthadoc serve --all --max-memory 6GB",
                )
            snapshot = (0.0, 0.0)
        gate = MemoryGate(total_mb=snapshot[0], used_mb=snapshot[1], budget_mb=budget_mb)
        typer.echo(f"Starting wikis one at a time. Limit: {gate.describe()}")
    else:
        typer.echo("All registered wikis are already running.")
    running: list[tuple[str, int, str, str]] = []   # (name, port, domain, memory text)
    measured: list[float] = []
    skipped: list[str] = []

    for name, entry in registry.items():
        port_val = entry.get("port")
        wiki_path = Path(entry["path"])
        if name in already_running:
            typer.echo(f"  {name}: already running on port {port_val}")
            running.append((name, port_val, _wiki_domain(wiki_path), "already running"))
            continue
        if skipped:                       # the limit was already hit; the rest wait
            skipped.append(name)
            continue
        next_cost = max(sum(measured) / len(measured), DEFAULT_WIKI_ESTIMATE_MB * 0.6) \
            if measured else DEFAULT_WIKI_ESTIMATE_MB
        assert gate is not None           # a wiki that needs starting implies the gate exists
        if not gate.allows_next(started=len(measured), next_cost_mb=next_cost):
            skipped.append(name)
            continue

        # Per-wiki PID/log details are only useful when debugging: shown with --verbose.
        spawned = _spawn_background_for_path(wiki_path, name, extra_args, quiet=not verbose)
        if spawned is None:
            continue
        pid, port = spawned
        from synthadoc.cli._local import wiki_uses_tls
        if not _wait_for_health(port, tls=wiki_uses_tls(Path(wiki_path))):
            typer.echo(f"  {name}: did not answer on port {port} within "
                       f"{int(_HEALTH_WAIT_SECONDS)}s, continuing", err=True)
        rss = process_memory_mb(pid)
        used_by_wiki = rss if rss else DEFAULT_WIKI_ESTIMATE_MB
        measured.append(used_by_wiki)
        gate.add_started(used_by_wiki)
        latest = system_memory_mb()
        if latest is not None:
            gate.update_used(latest[1])
        running.append((name, port, _wiki_domain(wiki_path), f"{used_by_wiki:.0f} MB"))
        typer.echo(f"  {name}: started ({used_by_wiki:.0f} MB)")

    _print_serve_all_summary(running, skipped, measured)


_DOMAIN_COLUMN_MAX = 28


def _short(text: str, width: int = _DOMAIN_COLUMN_MAX) -> str:
    """Truncate with ``...`` so one long domain cannot push the table out of line."""
    return text if len(text) <= width else text[: width - 3].rstrip() + "..."


def _print_serve_all_summary(
    running: list[tuple[str, int, str, str]],
    skipped: list[str],
    measured: list[float],
) -> None:
    """One summary, identical in layout for every limit mode.

    Both sections are always shown (an empty one says ``none``), so the default
    and ``--max-memory`` runs read the same.
    """
    typer.echo("\nSummary")
    typer.echo(f"  Running ({len(running)}):")
    if running:
        rows = [(n, p, _short(d), m) for n, p, d, m in running]
        w_name = max(len(r[0]) for r in rows)
        w_dom = max(len(r[2]) for r in rows)
        for name, port, domain, mem in rows:
            typer.echo(f"    {name:<{w_name}}  port {port}  {domain:<{w_dom}}  {mem}")
    else:
        typer.echo("    none")
    if measured:
        typer.echo(f"  Started {len(measured)} wiki(s) using about "
                   f"{format_memory_display(sum(measured))} in total.")

    typer.echo(f"  Skipped ({len(skipped)}):")
    if skipped:
        for name in skipped:
            typer.echo(f"    synthadoc serve -w {name} --background")
        per_wiki = (sum(measured) / len(measured)) if measured else DEFAULT_WIKI_ESTIMATE_MB
        suggestion = format_memory_size(
            suggest_budget_mb(sum(measured), per_wiki, len(skipped)))
        typer.echo(f"\nNot started because of the memory limit. "
                   f"To start them too: synthadoc serve --all --max-memory {suggestion}")
    else:
        typer.echo("    none")
    typer.echo("To stop all running wikis: synthadoc stop --all")


def _apply_provider_override(cfg, provider_name: str) -> None:
    """Override the provider field on all agent configs in cfg in-place."""
    from synthadoc.config import KNOWN_PROVIDERS
    if provider_name not in KNOWN_PROVIDERS:
        E.cli_error(
            E.CFG_UNKNOWN_PROVIDER,
            f"Unknown provider: {provider_name!r}",
            f"Supported providers: {', '.join(sorted(KNOWN_PROVIDERS))}",
        )
    cfg.agents.default.provider = provider_name
    for slot in ("ingest", "query", "lint", "skill", "adversarial", "workflow"):
        override = getattr(cfg.agents, slot, None)
        if override is not None:
            override.provider = provider_name


@app.command("serve")
def serve_cmd(
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    port: Optional[int] = typer.Option(None, "--port",
        help="Port override. Defaults to [server] port in config (7070)."),
    mcp_only: bool = typer.Option(False, "--mcp-only"),
    http_only: bool = typer.Option(False, "--http-only"),
    verbose: bool = typer.Option(False, "--verbose", "-v",
        help="Set console log level to DEBUG (file always logs DEBUG)."),
    background: bool = typer.Option(False, "--background", "-b",
        help="Detach the server to the background. Banner is shown then the shell is released; "
             "all subsequent logs go to the wiki log file."),
    provider_override: Optional[str] = typer.Option(
        None, "--provider",
        help="Override config.toml provider for all agents for this server session "
             "(e.g. anthropic, claude-code, opencode). Does not require editing config.toml.",
    ),
    host: Optional[str] = typer.Option(
        None, "--host",
        help="Bind address override (e.g. 0.0.0.0 for Docker or remote access). "
             "Defaults to [server] host in config (127.0.0.1).",
    ),
    all_wikis: bool = typer.Option(False, "--all",
        help="Start all registered wikis in background, one at a time, within a memory limit."),
    max_memory: Optional[str] = typer.Option(
        None, "--max-memory",
        help="With --all: most memory the started wikis may use in total, with a unit "
             "(e.g. 6GB or 6000MB). Without it, --all stops before the machine passes "
             "about 60%% memory use.",
    ),
):
    """Start MCP + HTTP API servers (localhost only).

    Each wiki declares its port in .synthadoc/config.toml:

        [server]
        port = 7071

    Run one server per wiki on its own port, then set the matching
    Server URL in the Obsidian plugin settings for each vault.
    """
    if max_memory is not None and not all_wikis:
        raise typer.BadParameter("--max-memory only applies together with --all.",
                                 param_hint="--max-memory")
    if all_wikis:
        _serve_all(max_memory, provider_override, host, verbose)
        return

    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)

    import uvicorn
    from synthadoc.config import load_config
    from synthadoc.core.logging_config import setup_logging

    root = resolve_wiki_path(wiki)
    _wiki_is_path = wiki.startswith(".") or "/" in wiki or os.sep in wiki

    # Doubled-path guard runs before load_config so we read the right config.toml.
    # When the user is inside the wiki directory (e.g. CWD=/home/user/alpha, wiki="alpha"),
    # resolve_wiki_path returns Path("alpha") which resolves to CWD/alpha — non-existent.
    # Only trust CWD when its directory name matches the requested wiki to avoid picking
    # up a different wiki's path when running from inside another wiki directory.
    abs_root = root.resolve()
    if (
        not abs_root.exists()
        and not _wiki_is_path
        and Path.cwd().name == wiki
        and (Path.cwd() / ".synthadoc" / "config.toml").exists()
    ):
        abs_root = Path.cwd().resolve()

    try:
        cfg = load_config(project_config=abs_root / ".synthadoc" / "config.toml")
    except E.ConfigError as exc:
        E.cli_error(exc.code, str(exc), exc.hint)

    # Name-based wikis (e.g. -w my-wiki) require a registry entry — the name
    # alone does not locate the wiki on disk.
    # Path-based wikis (e.g. -w /wiki in Docker, -w . from inside the wiki dir)
    # are self-describing: config.toml loaded above is proof the wiki is valid.
    if wiki not in read_registry_all() and not _wiki_is_path:
        _raise_wiki_not_registered(wiki, known_root=abs_root, known_port=cfg.server.port)
    effective_port = port if port is not None else cfg.server.port
    if host is not None:
        cfg.server.host = host
    # The admin port is derived from the port the server really listens on, so two servers
    # that differ only by --port cannot collide on it.
    cfg.server.port = effective_port
    if cfg.auth.enforce:
        from synthadoc.config import admin_port_range_error
        problem = admin_port_range_error(cfg.server)       # the config-time check ran on the file's port
        if problem:
            E.cli_error(E.SRV_PORT_IN_USE, problem,
                        "Use a lower --port, or set [server] admin_port in the wiki's config.toml.")
    if cfg.auth.enforce and cfg.server.admin_port and cfg.server.admin_port == effective_port:
        E.cli_error(E.SRV_PORT_IN_USE,
                    f"[server] admin_port {cfg.server.admin_port} is the same as the port in use.",
                    "Set a different [server] admin_port in the wiki's config.toml.")

    if provider_override:
        _apply_provider_override(cfg, provider_override)

    provider = cfg.agents.resolve("ingest").provider

    _auth_startup_notice(cfg, abs_root, wiki, mcp_only)

    # With enforcement on there is a second, loopback-only listener that takes only the
    # local admin key; make the key now and tell the plugin where both are.
    admin_status = _prepare_admin_listener(cfg, abs_root, mcp_only=mcp_only)
    admin_wanted = admin_status is not None

    # Keep registry and plugin in sync if config.toml port was manually changed
    _sync_registry_port(wiki or "", effective_port,
                        admin_port=cfg.server.effective_admin_port if admin_wanted else None)
    _sync_plugin(root, cfg, effective_port, admin_status)

    # Pre-flight checks — run before binding the port or starting workers
    _check_wiki(root, wiki_arg=wiki or "")

    # Logging — must come after wiki root is validated so the logs dir can be created
    setup_logging(root, cfg=cfg.logs, verbose=verbose)

    _check_api_key(cfg)

    # Propagate web_search config to env so WebSearchSkill can read it
    os.environ.setdefault(
        "SYNTHADOC_WEB_SEARCH_MAX_RESULTS",
        str(cfg.web_search.max_results),
    )
    if cfg.web_search.provider == "tavily" and not os.environ.get("TAVILY_API_KEY"):
        typer.echo(
            "Warning: TAVILY_API_KEY is not set. Web search jobs will fail.\n"
            "Get a free key at https://tavily.com",
            err=True,
        )

    if not mcp_only:
        _check_port(effective_port, host=cfg.server.host)
        if admin_wanted:
            _check_port(cfg.server.effective_admin_port, host=cfg.server.admin_host, admin=True)

    # Docker port-mismatch hint — visible in `docker logs` before anything else.
    # /.dockerenv is created by the Docker runtime in every container.
    if Path("/.dockerenv").exists():
        typer.echo(
            f"Docker: server will listen on port {effective_port} — "
            f"make sure your container was started with -p 127.0.0.1:{effective_port}:{effective_port}",
            err=True,
        )

    _check_network(provider)

    _print_banner = not os.environ.get(_NO_BANNER_ENV) and not mcp_only
    if _print_banner:
        mode = "MCP (stdio)" if mcp_only else "HTTP" if http_only else "HTTP + MCP"
        _agent_cfg = cfg.agents.resolve("default")
        _override_count = sum(
            1 for slot in ("ingest", "query", "lint", "skill", "adversarial", "workflow")
            if getattr(cfg.agents, slot, None) is not None
        )
        _llm_note = f"(+ {_override_count} override{'s' if _override_count != 1 else ''})" if _override_count else ""
        from synthadoc.cli._ownership import _in_container
        from synthadoc.integration.http_server import resolve_display_name
        _banner_kwargs = dict(port=effective_port, wiki=str(root), mode=mode,
                              provider=_agent_cfg.provider, model=_agent_cfg.model,
                              llm_note=_llm_note, display_name=resolve_display_name(cfg, root),
                              in_container=_in_container(), https=bool(cfg.server.tls_cert))

    if background:
        log_path = root / ".synthadoc" / "logs" / "synthadoc.log"
        _spawn_background(root, effective_port, log_path,
                          banner_kwargs=_banner_kwargs if _print_banner else None)
        return

    if _print_banner:
        from synthadoc.cli.logo import print_banner
        print_banner(**_banner_kwargs) # type: ignore

    # Lets `restore --force` see that this wiki is in use; the lock ends with the process.
    from synthadoc.core.server_lock import hold_server_lock
    hold_server_lock(root)

    if not mcp_only:
        from synthadoc.integration.http_server import create_app
        http_app = create_app(wiki_root=root, enable_mcp=not http_only,
                              bind_host=cfg.server.host)
        listeners = _make_listeners(http_app, cfg, effective_port, admin_wanted=admin_wanted)
        http_app.state.uvicorn_server = listeners.public          # kept for callers of the old name
        http_app.state.stop_listeners = listeners.request_stop    # /shutdown stops admin, then public
        # One handler for Ctrl-C, Ctrl-Break (Windows) and `docker stop` (SIGTERM): uvicorn
        # would otherwise let the last server started own them.
        _install_stop_handler(listeners)
        asyncio.run(listeners.run())
    else:
        from synthadoc.core.orchestrator import Orchestrator
        from synthadoc.integration.mcp_server import create_mcp_server

        async def _stdio_main() -> None:
            orch = Orchestrator(wiki_root=root, config=cfg)
            await orch.init()
            mcp = create_mcp_server(orchestrator=orch)
            try:
                await mcp.run_stdio_async()
            finally:
                await orch.close()

        asyncio.run(_stdio_main())
