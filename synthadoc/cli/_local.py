# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""How this machine reaches its own server.

With ``[server] tls_cert`` set the public port speaks only HTTPS, and its certificate names
the public address (``wiki.example.com``), not ``127.0.0.1``. Every call from this machine to a
server on this machine therefore goes through :func:`local_server`, which returns the URL and
the matching ``verify`` value together so they cannot be separated.

Certificate checking is switched off only for the literal ``127.0.0.1`` built here: the
connection never leaves the machine, which is exactly as much trust as plain loopback HTTP
gave before. A name from config, a registry entry with another host, or a redirect target is
never passed through this and is always verified.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class LocalServer:
    url: str          # base URL, no trailing slash
    verify: bool      # the ``verify=`` argument for httpx


class LocalUrl(str):
    """A base URL string that remembers its own ``verify`` value, so it can travel through code
    that passes plain strings (the cross-wiki agent's target list) without the two being
    separated. Any plain ``str`` has no such attribute and is verified: only a URL built by
    this module is ever relaxed."""
    verify: bool

    def __new__(cls, url: str, verify: bool) -> "LocalUrl":
        obj = super().__new__(cls, url)
        obj.verify = verify
        return obj

    def __getnewargs__(self):                    # copy and pickle rebuild through __new__
        return (str(self), self.verify)


def verify_for(url: str) -> bool:
    """The ``verify=`` value for a call to *url*: relaxed only for a :class:`LocalUrl`."""
    return bool(getattr(url, "verify", True))


def local_server(port: int, tls: bool) -> LocalServer:
    if tls:
        return LocalServer(f"https://127.0.0.1:{port}", False)
    return LocalServer(f"http://127.0.0.1:{port}", True)


def local_server_for(cfg) -> LocalServer:
    """The wiki's own public listener, from its loaded config."""
    return local_server(cfg.server.port, bool(cfg.server.tls_cert))


def wiki_uses_tls(wiki_root: Path) -> Optional[bool]:
    """Whether the wiki at *wiki_root* serves TLS, read from its ``config.toml``; ``None`` when
    that cannot be read. Never raises."""
    try:
        with open(Path(wiki_root) / ".synthadoc" / "config.toml", "rb") as handle:
            server = tomllib.load(handle).get("server", {})
        cert = server.get("tls_cert")
        return isinstance(cert, str) and bool(cert.strip())      # as the server reads it
    except Exception:                                    # noqa: BLE001 - unknown, not an error
        return None


def probe_scheme(port: int, timeout: float = 1.0, *, tls: Optional[bool] = None) -> Optional[bool]:
    """``True`` if a synthadoc server answers ``/health`` over TLS on ``127.0.0.1:port``,
    ``False`` if over plain HTTP, ``None`` if nothing answers. See :func:`probe_loopback`."""
    import httpx
    for use_tls in ((tls,) if tls is not None else (False, True)):
        server = local_server(port, use_tls)
        try:
            httpx.get(f"{server.url}/health", timeout=timeout, trust_env=False, verify=server.verify)
            return use_tls
        except Exception:                                # noqa: BLE001 - any failure is "no"
            continue
    return None


def probe_loopback(port: int, timeout: float = 1.0, *, tls: Optional[bool] = None) -> bool:
    """True if a synthadoc server answers ``/health`` on ``127.0.0.1:port``. No credential is
    sent. With *tls* known only that scheme is tried; unknown (``None``) tries plain HTTP and
    then HTTPS, so a wiki whose config cannot be read is still found."""
    return probe_scheme(port, timeout, tls=tls) is not None
