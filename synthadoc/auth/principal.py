# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The identity of a request: one object for scope checks, the chat gate and the audit log."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional

from synthadoc.auth.keys import SCOPES


@dataclass(frozen=True)
class Principal:
    id: str                  # the key id for an API key
    type: str                # "api_key", "user", "local_admin" or "local"
    name: str
    role: Optional[str]      # a label; ``scopes`` is authoritative
    scopes: frozenset[str]
    wiki_id: Optional[str]
    # Set for a signed-in user: which session, and whether they must replace a password an
    # administrator chose before doing anything else.
    session_id: Optional[str] = None
    must_change_password: bool = False

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    @property
    def subject(self) -> str:
        """The owner string for what this principal creates. Prefixed with the type so a
        key id and a user id can never be equal."""
        return f"{self.type}:{self.id}"


# Every request when enforcement is off: the server behaves as it did before authentication.
LOCAL = Principal("local", "local", "local", None, frozenset(SCOPES), None)


def principal_of(scope: Mapping) -> Optional[Principal]:
    """The principal the middleware put on an ASGI scope.

    ``None`` means the request did not pass through it: treat that as **deny**, never as
    ``LOCAL``.
    """
    return (scope.get("state") or {}).get("principal")
