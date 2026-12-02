# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Who may use a chat session: its owner, and an administrator who only reads.

Every route that takes a session id calls :func:`authorize_session`. A session that does
not exist and one that belongs to someone else give the same answer, so an id cannot be
probed.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import HTTPException

from synthadoc.auth.principal import Principal

UNKNOWN_SESSION = "Unknown session"
_log = logging.getLogger(__name__)


def _unknown() -> HTTPException:
    return HTTPException(status_code=404, detail=UNKNOWN_SESSION)


async def authorize_session(
    audit,
    principal: Optional[Principal],
    session_id: str,
    *,
    create_mode: Optional[str] = None,
    admin_read: bool = False,
) -> None:
    """Allow the request or raise ``404 Unknown session``.

    - The owner may always use the session.
    - An administrator may read it (*admin_read*) but never continue it.
    - A session with no owner (made before owners existed) is administrators' to read;
      with enforcement off, the one local caller uses it as before.
    - An id that does not exist is created for the caller when *create_mode* is given,
      otherwise it is unknown.
    - No principal means the request skipped the middleware: deny.
    """
    if principal is None:
        raise _unknown()
    exists, owner = await audit.get_session_owner(session_id)
    if not exists:
        if create_mode is None:
            raise _unknown()
        await audit.create_session(session_id, create_mode, principal.subject)
        # The insert ignores an id someone else just took: confirm the row is ours.
        _, owner = await audit.get_session_owner(session_id)
        if owner != principal.subject:
            raise _unknown()
        return
    if owner is not None and owner == principal.subject:
        return
    if principal.type == "local" and owner in (None, "local:local"):
        return  # enforcement off: the one local caller uses everything that predates owners
    if admin_read and principal.has_scope("admin"):
        return
    raise _unknown()


def mask_messages(messages: list[dict]) -> list[dict]:
    """A copy of *messages* with credentials in the text masked (best effort), for an
    administrator reading someone else's conversation."""
    from synthadoc.skills.masking import redact_credentials

    return [{**m, "content": redact_credentials(m.get("content") or "")} for m in messages]


def audit_admin_read(principal: Principal, session_id: str) -> None:
    """Record that an administrator read another principal's session.

    Logged for now; the audit log (step 9) will keep it with the principal.
    """
    _log.info("admin read of session %s by %s", session_id, principal.subject)


def may_confirm(principal: Optional[Principal], run_owner: Optional[str], *, known: bool) -> bool:
    """Whether *principal* may answer a pending run started by *run_owner*.

    A run nobody recorded (*known* false or no owner) is the local caller's only.
    """
    if principal is None:
        return False
    if known and run_owner is not None:
        return run_owner == principal.subject
    return principal.type == "local"
