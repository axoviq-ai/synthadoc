# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

"""Shared HTTP client helpers for CLI thin-client commands.

Every call goes to this machine and may carry a key, so none of them reads proxy settings
(``trust_env=False``): httpx would otherwise send even a 127.0.0.1 request to ``HTTP_PROXY``."""

import httpx
import typer
from typing import NoReturn

from synthadoc.config import load_config, Config as _Config
from synthadoc.cli._credentials import NoCredential, Target, target_for
from synthadoc.cli._wiki import (
    resolve_wiki_path, _raise_wiki_not_registered,
)
from synthadoc import errors as E


def server_local(wiki: str):
    """Return (LocalServer, config): the base URL and the ``verify`` value that go with it."""
    from synthadoc.cli._local import local_server_for
    _url, cfg = _server_info(wiki)
    return local_server_for(cfg), cfg


def _server_info(wiki: str) -> tuple[str, _Config]:
    """Return (base_url, config) for the wiki's server."""
    root = resolve_wiki_path(wiki)
    config_path = root / ".synthadoc" / "config.toml"
    if not config_path.exists():
        _raise_wiki_not_registered(wiki)
    try:
        cfg = load_config(project_config=config_path)
    except E.ConfigError as exc:
        E.cli_error(exc.code, str(exc), exc.hint)
    from synthadoc.cli._local import local_server_for
    return local_server_for(cfg).url, cfg


def _call_target(wiki: str) -> tuple[Target, _Config]:
    """Where to send a request for *wiki* and with which credential (none when enforcement
    is off, which is the behaviour before authentication existed)."""
    url, cfg = _server_info(wiki)
    if cfg.auth.enforce is not True:
        from synthadoc.cli._local import local_server_for
        return Target(url, verify=local_server_for(cfg).verify), cfg
    try:
        return target_for(resolve_wiki_path(wiki), cfg), cfg
    except NoCredential as exc:
        E.cli_error(E.SRV_NO_CREDENTIAL, exc.message, exc.hint)


def call_target(wiki: str) -> tuple[str, dict[str, str], str, bool]:
    """``(url, headers, kind, verify)`` for commands that make their own request (export)."""
    target, _cfg = _call_target(wiki)
    return target.url, target.headers, target.kind, target.verify


def http_error(exc: httpx.HTTPStatusError, kind: str) -> NoReturn:
    """One message when the server refuses our credential: it names the kind and never a
    value (the server's own text is not echoed: it may quote what was sent). A ``401`` is
    always a credential problem. A ``403`` is one only when it is the middleware's own
    "Not permitted" (the key lacks the scope): the admin key holds every scope, and other
    403s (a provider quota error, a protected source) keep the server's message."""
    status = exc.response.status_code
    if kind == "none" and status == 401:
        E.cli_error(E.SRV_HTTP_ERROR,
                    "The server requires a key and this CLI sent none (401).",
                    "Check that [auth] enforce in this wiki's config.toml matches the running "
                    "server. If the server runs somewhere else (Docker) or was started by an "
                    "older build, set SYNTHADOC_API_KEY to an API key.")
    if kind != "none" and (status == 401 or (
            status == 403 and kind == "env" and _detail(exc.response) == "Not permitted")):
        if kind == "env":
            what = "the key in SYNTHADOC_API_KEY"
            hint = ("It may be revoked or expired, or lack the scope this command needs "
                    "(synthadoc key list shows the keys).")
        else:
            what = "the local admin key"
            hint = ("The admin key may have been replaced since the server started: restart "
                    "the server. Also check that [auth] enforce matches the running server.")
        E.cli_error(E.SRV_HTTP_ERROR, f"The server refused {what} ({status}).", hint)
    E.cli_error(E.SRV_HTTP_ERROR, f"Server returned {status}: {_detail(exc.response)}")


_http_error = http_error


def get(wiki: str, path: str, timeout: int | None = None, **params) -> dict:
    target, cfg = _call_target(wiki)
    t = timeout if timeout is not None else cfg.server.client_timeout_seconds
    try:
        resp = httpx.get(f"{target.url}{path}", params=params, headers=target.headers or None,
                         timeout=t, trust_env=False, verify=target.verify)
        resp.raise_for_status()
        return resp.json()
    except httpx.ConnectError:
        _no_server(wiki)
    except httpx.ReadTimeout:
        _timeout_error(path, t)
    except httpx.HTTPStatusError as e:
        _http_error(e, target.kind)


def post(wiki: str, path: str, body: dict, timeout: int | None = None,
         *, llm: bool = False) -> dict:
    """POST *body* to *path* and return the JSON response.

    *timeout* overrides the config value when given.
    *llm=True* selects ``client_llm_timeout_seconds`` (default 180 s) instead of
    the general ``client_timeout_seconds`` (default 60 s) — use it for endpoints
    that block on a full LLM call (e.g. ``/analyse``, ``/context/build``).
    """
    target, cfg = _call_target(wiki)
    if timeout is not None:
        t = timeout
    elif llm:
        t = cfg.server.client_llm_timeout_seconds
    else:
        t = cfg.server.client_timeout_seconds
    try:
        resp = httpx.post(f"{target.url}{path}", json=body, headers=target.headers or None,
                          timeout=t, trust_env=False, verify=target.verify)
        resp.raise_for_status()
        return resp.json()
    except httpx.ConnectError:
        _no_server(wiki)
    except httpx.ReadTimeout:
        _timeout_error(path, t)
    except httpx.HTTPStatusError as e:
        _http_error(e, target.kind)


def delete(wiki: str, path: str) -> dict:
    target, cfg = _call_target(wiki)
    try:
        resp = httpx.delete(f"{target.url}{path}", headers=target.headers or None, timeout=10,
                            trust_env=False, verify=target.verify)
        resp.raise_for_status()
        return resp.json()
    except httpx.ConnectError:
        _no_server(wiki)
    except httpx.HTTPStatusError as e:
        _http_error(e, target.kind)


def get_stream(wiki: str, path: str, timeout: int | None = None, **params):
    """Yield (event_name, data_dict) tuples from an SSE endpoint.

    *timeout* overrides the config value when given; otherwise uses
    ``client_stream_timeout_seconds`` (default 120 s).
    """
    import json as _json
    target, cfg = _call_target(wiki)
    t = timeout if timeout is not None else cfg.server.client_stream_timeout_seconds
    # Keep server-side LLM timeout in sync with the HTTP client timeout so the
    # server doesn't cancel before the client gives up (or vice-versa).
    params.setdefault("timeout_seconds", t)
    full_url = f"{target.url}{path}"
    try:
        with httpx.Client(timeout=t, trust_env=False, verify=target.verify) as client:
            with client.stream("GET", full_url, params=params,
                               headers=target.headers or None) as resp:
                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError:
                    resp.read()   # the message is in the body, and a streamed body is unread
                    raise
                event_name = "message"
                for line in resp.iter_lines():
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        raw = line[5:].strip()
                        try:
                            data = _json.loads(raw)
                        except _json.JSONDecodeError:
                            data = {"raw": raw}
                        yield event_name, data
                        event_name = "message"
    except httpx.ConnectError:
        _no_server(wiki)
    except httpx.ReadTimeout:
        _timeout_error(path, t)
    except httpx.HTTPStatusError as e:
        _http_error(e, target.kind)


def _timeout_error(path: str, timeout: int) -> NoReturn:
    if "/query" in path:
        E.cli_error(
            E.QUERY_TIMEOUT,
            f"The query timed out waiting for the LLM to respond ({timeout} s).",
            f"The wiki server is still running. Try again with --timeout {timeout * 2}. "
            "Local models on CPU-only machines are significantly slower than GPU-accelerated "
            "or cloud inference — consider switching to a cloud provider (e.g. gemini-2.5-flash-lite, free).",
        )
    elif "/jobs" in path:
        E.cli_error(
            E.QUERY_TIMEOUT,
            f"The server did not respond to '{path}' within {timeout} s.",
            "The server may be busy processing a large file (e.g. a PDF). "
            "Wait a moment and try again.",
        )
    else:
        E.cli_error(
            E.QUERY_TIMEOUT,
            f"The request timed out waiting for the server to respond ({timeout} s).",
            "The wiki server is still running. Try again, or raise "
            "client_llm_timeout_seconds in [server] of .synthadoc/config.toml.",
        )


def _detail(response: httpx.Response) -> str:
    """Extract FastAPI's detail string from a JSON error response, or return raw text."""
    try:
        return response.json()["detail"]
    except Exception:
        return response.text.strip()


def _no_server(wiki: str) -> NoReturn:
    E.cli_error(
        E.SRV_NOT_RUNNING,
        f"No synthadoc server is running for wiki '{wiki}'.",
        f"Start it with:\n  synthadoc serve -w {wiki}",
    )
