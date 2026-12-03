# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The sign-in session token, the CSRF token derived from it, and the cookie name.

A token is ``sds_<12 hex session id>_<64 hex secret>``. Only ``sha256(secret)`` is stored,
so a copy of ``auth.db`` cannot sign anyone in. The CSRF token is an HMAC of the secret: it
is derived on demand, never stored and never put in a cookie, so a page can only learn it
from a response it is allowed to read. The prefix differs from an API key's (``sd_``) so
redaction can match either anywhere.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from typing import Optional

SESSION_PREFIX = "sds"
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_SECRET_RE = re.compile(r"^[0-9a-f]{64}$")
_CSRF_CONTEXT = b"synthadoc-csrf"
_COOKIE_PREFIX = "synthadoc_sid_"
_UNSAFE_IN_COOKIE_NAME = re.compile(r"[^A-Za-z0-9_-]")


@dataclass(frozen=True)
class NewSession:
    session_id: str
    secret: str
    secret_hash: str

    @property
    def token(self) -> str:
        return f"{SESSION_PREFIX}_{self.session_id}_{self.secret}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def generate_session() -> NewSession:
    session_id = secrets.token_hex(6)
    secret = secrets.token_hex(32)
    return NewSession(session_id, secret, hash_secret(secret))


def parse_session_token(text: object) -> Optional[tuple[str, str]]:
    """``(session_id, secret)`` for a well-formed token, else ``None``. Never raises."""
    if not isinstance(text, str):
        return None
    parts = text.strip().split("_")
    if len(parts) != 3 or parts[0] != SESSION_PREFIX:
        return None
    session_id, secret = parts[1], parts[2]
    if not (_ID_RE.match(session_id) and _SECRET_RE.match(secret)):
        return None
    return session_id, secret


def csrf_token(secret: str) -> str:
    """The CSRF token of the session whose secret is *secret*."""
    return hmac.new(secret.encode("ascii"), _CSRF_CONTEXT, hashlib.sha256).hexdigest()


def cookie_name(wiki_id: str) -> str:
    """One cookie name per wiki: browsers do not separate cookies by port, so two wikis on
    one host would otherwise overwrite each other's sign-in."""
    return _COOKIE_PREFIX + _UNSAFE_IN_COOKIE_NAME.sub("", wiki_id)
