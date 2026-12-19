# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Who may use a chat session: its owner, and an administrator who only reads.

Every route that takes a session id calls :func:`authorize_session`. A session that does
not exist and one that belongs to someone else give the same answer, so an id cannot be
probed.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from fastapi import HTTPException

from synthadoc.auth.principal import Principal

UNKNOWN_SESSION = "Unknown session"
_log = logging.getLogger(__name__)

# What the server issues (a UUID) and what simple clients choose. The id reaches logs and
# keys, so nothing else is accepted.
SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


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
    - With enforcement off, the one local caller uses every session on this wiki, including
      one with no owner (made before owners existed) and one stamped with a real owner from
      an earlier period when enforcement was briefly on: ``principal.type == "local"`` only
      ever happens with enforcement off, so there is no other caller it could belong to.
    - An id that does not exist is created for the caller when *create_mode* is given,
      otherwise it is unknown.
    - No principal means the request skipped the middleware: deny.
    - An id that is not plain (letters, digits, ``_``, ``-``; at most 64) is ``400``.
    """
    if SESSION_ID_RE.fullmatch(session_id) is None:
        raise HTTPException(status_code=400, detail="Invalid session id")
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
    if principal.type == "local":
        return  # enforcement off: the one local caller uses every session, whoever owns it
    if admin_read and principal.has_scope("admin"):
        return
    raise _unknown()


def mask_messages(messages: list[dict]) -> list[dict]:
    """A copy of *messages* with credentials in the text masked (best effort), for an
    administrator reading someone else's conversation."""
    from synthadoc.skills.masking import redact_credentials

    def clean(value):
        if isinstance(value, str):
            return redact_credentials(value)
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    return [{**m, "content": redact_credentials(m.get("content") or ""),
             **{k: clean(m[k]) for k in ("citations", "gap_suggestions") if k in m}}
            for m in messages]


def mask_session_rows(rows: list[dict], principal: Principal) -> list[dict]:
    """The session list as *principal* may see it: text from other principals' sessions
    is masked, their own is shown as it is. Every row says whether the caller may continue
    it (``mine``): an administrator lists and reads other people's runs but cannot continue
    them, and the web UI needs to know that before the user types into one."""
    from synthadoc.skills.masking import redact_credentials

    if principal.type == "local":
        return [{**r, "mine": True} for r in rows]
    return [{**r, "mine": True} if r.get("owner") == principal.subject else {
        **r, "mine": False, "first_q": redact_credentials(r.get("first_q") or ""),
        "questions": [redact_credentials(q) for q in r.get("questions") or []]} for r in rows]


def audit_admin_read(principal: Principal, session_id: str) -> None:
    """Record that an administrator read another principal's session.

    Logged here; the route also writes a ``session_admin_read`` audit row with the principal.
    """
    _log.info("admin read of session %s by %s", session_id, principal.subject)


def may_confirm(principal: Optional[Principal], run_owner: Optional[str], *, known: bool) -> bool:
    """Whether *principal* may answer a pending run started by *run_owner*.

    A run nobody recorded (*known* false or no owner) is the local caller's only. With
    enforcement off, the one local caller may answer any run, including one stamped with a
    real owner from an earlier period when enforcement was briefly on: ``principal.type ==
    "local"`` only ever happens with enforcement off, so there is no other caller it could
    belong to.
    """
    if principal is None:
        return False
    if principal.type == "local":
        return True
    if known and run_owner is not None:
        return run_owner == principal.subject
    return False
