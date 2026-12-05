# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which commands may be scheduled from chat: routine maintenance of this wiki only.

A scheduled command runs on the host with the server's own rights, so the words coming from
a chat message are matched exactly against a short list — the same list, via the same parser
(``core/schedule_ops.py``), that decides how a fired entry is dispatched (step 7 design doc,
4.3): there is no op that is "allowed but undispatchable". Anything else is added on the host
with ``synthadoc schedule add``.
"""
from __future__ import annotations

from synthadoc.core.schedule_ops import parse_schedulable

NOT_SCHEDULED = (
    "**Not scheduled.** From chat you can schedule `lint run`, `scaffold`, or `ingest` of a "
    "URL, a search, or a file inside this wiki. For anything else, run "
    "`synthadoc schedule add` on the machine that hosts the wiki."
)


def is_chat_schedulable(op: str) -> bool:
    """True only when every word of *op* is expected. ``-w`` / ``--wiki`` is never allowed."""
    return parse_schedulable(op) is not None
