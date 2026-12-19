# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which credential a server-backed CLI command sends, and to which listener.

With enforcement on: ``SYNTHADOC_API_KEY`` (or ``_FILE``) if set, sent to the public URL, so a
CI job can hold a least-privilege key; otherwise the local admin key read from the secret
home, sent to the loopback admin listener. Never a command-line flag, never logged.
"""
from __future__ import annotations

import hmac
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from synthadoc.auth import admin_key
from synthadoc.cli._wiki import url_host
from synthadoc.config import Config
from synthadoc.security.secret_store import SecretStoreError, env_or_file

ENV_NAME = "SYNTHADOC_API_KEY"
_BOM = chr(0xFEFF)      # a byte-order mark, spelt out so no invisible character is in the source
_KEY_SHAPE = re.compile(r"^sd_[0-9a-f]{12}_[0-9a-f]{64}$")
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_FIX = (f"Set {ENV_NAME} (or {ENV_NAME}_FILE) to an API key, or run this on the machine "
        "where the wiki's server runs as the same user (its local admin key is read from "
        "SYNTHADOC_HOME).")


class NoCredential(Exception):
    """Enforcement is on and the CLI has nothing to send. ``message`` and ``hint`` never hold
    a key."""

    def __init__(self, message: str, hint: str = _FIX) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class Target:
    url: str
    headers: dict[str, str] = field(default_factory=dict, repr=False)   # holds the key
    kind: str = "none"          # "none", "env" or "admin"
    verify: bool = True         # False only for the literal 127.0.0.1 of a TLS server (see _local)


def _env_key() -> str | None:
    try:
        secret = env_or_file(ENV_NAME)
    except SecretStoreError:
        raise NoCredential(f"The key file named by {ENV_NAME}_FILE cannot be read.") from None
    if secret is None:
        return None
    key = secret.reveal().decode("utf-8", "replace").lstrip(_BOM).strip()
    if not _KEY_SHAPE.match(key):
        raise NoCredential(f"{ENV_NAME} does not hold an API key (it should look like "
                           "sd_<12 hex>_<64 hex>).")
    return key


def _http_get(url: str, params: dict, timeout: float):
    """One unauthenticated GET that ignores proxy settings (this is a loopback check)."""
    import httpx
    with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
        return client.get(url, params=params)


def server_proves_key(url: str, key: str, *, timeout: float = 2.0) -> bool:
    """Does whatever answers at *url* hold the admin key? Asks ``/health`` with a fresh random
    challenge and checks the keyed hash it returns. Any other outcome (nothing listening, a
    timeout, an older server, a wrong or missing proof) is ``False``, so the key is not sent."""
    challenge = secrets.token_hex(32)
    try:
        reply = _http_get(f"{url}/health", {"challenge": challenge}, timeout)
        answer = reply.json().get("proof") if reply.status_code == 200 else None
    except Exception:                                    # noqa: BLE001 - any failure means "no"
        return False
    return isinstance(answer, str) and hmac.compare_digest(
        answer.encode("ascii", "replace"), admin_key.proof(key, challenge).encode("ascii"))


def target_for(wiki_root: Path, cfg: Config, *, allow_env: bool = True) -> Target:
    """The URL and headers for a call to this wiki's server. ``allow_env=False`` is for a
    command that visits many wikis (``status --all``): one wiki's API key must not be sent to
    every other wiki's port."""
    from synthadoc.cli._local import local_server_for
    local = local_server_for(cfg)
    public = local.url
    if cfg.auth.enforce is not True:                 # identity, so a mocked config sends nothing
        return Target(public, verify=local.verify)
    key = _env_key() if allow_env else None
    if key is not None:
        return Target(public, {"Authorization": f"Bearer {key}"}, "env", local.verify)
    if str(cfg.server.admin_host).lower() not in _LOOPBACK:
        raise NoCredential("The admin listener is not on a loopback address, so the local admin "
                           "key is not sent to it.")
    secret = admin_key.read_admin_key(wiki_root)
    if secret is None:
        raise NoCredential("This wiki requires a key and the CLI has none to send.")
    admin = f"http://{url_host(cfg.server.admin_host)}:{cfg.server.effective_admin_port}"
    key = admin_key.clean_key(secret.reveal())
    if not server_proves_key(admin, key):
        # Nothing is listening, or what is does not hold the key (a process that grabbed a
        # free port, an older server): the key is not sent. The request still goes out
        # without it, and a stopped server answers "not running".
        return Target(admin)
    return Target(admin, {"Authorization": "Bearer " + key}, "admin")
