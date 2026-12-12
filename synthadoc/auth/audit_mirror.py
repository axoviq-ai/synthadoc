# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Put auth events into the wiki audit log, from code that has no event loop (the CLI).

``auth.db`` keeps the tamper-resistant record of key and user changes (it lives outside the
wiki folder). The wiki's ``audit.db`` is where an operator reads everything else, so the same
events are copied there with the actor. The copy is best effort and **never** fails the
command that caused it: a missing, locked or older database is a logged skip.

``SignInAuditGate`` bounds the ``signin_failed`` rows, because a flood of failures from many
addresses or names must not fill the log (the throttle only bounds one address and name).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

_BUSY_SECONDS = 2.0
PAIR_WINDOW = 15 * 60.0
HOUR = 3600.0
MAX_FAILURE_ROWS_PER_HOUR = 60


def write_audit_event(wiki_root: Path, event: str, metadata: dict, actor: Optional[str],
                      *, busy_seconds: float = _BUSY_SECONDS) -> bool:
    """Append one row to ``<wiki>/.synthadoc/audit.db``. ``True`` when it was written.

    Creates nothing: with no ``audit.db`` (the wiki was never served) there is nothing to
    mirror into. Never raises.
    """
    path = Path(wiki_root) / ".synthadoc" / "audit.db"
    if not path.is_file():
        return False
    row = (event, datetime.now(timezone.utc).isoformat(), json.dumps(metadata, sort_keys=True), actor)
    sql = "INSERT INTO audit_events (event,timestamp,metadata,actor) VALUES (?,?,?,?)"
    try:
        with closing(sqlite3.connect(path, timeout=busy_seconds, isolation_level=None)) as db:
            db.execute(f"PRAGMA busy_timeout = {int(busy_seconds * 1000)}")
            db.execute("PRAGMA journal_mode = WAL")
            try:
                db.execute(sql, row)
            except sqlite3.OperationalError as exc:
                if "actor" not in str(exc):
                    raise
                # Written by a server older than this column: add it, then retry once.
                db.execute("ALTER TABLE audit_events ADD COLUMN actor TEXT DEFAULT NULL")
                db.execute(sql, row)
        return True
    except Exception as exc:                          # noqa: BLE001 - never fail the caller
        logger.warning("could not copy the %s event to the audit log: %s", event, exc)
        return False


class SignInAuditGate:
    """Which failed sign-ins get an audit row.

    The first failure per (address, account name) in 15 minutes, while fewer than 60 such rows
    were written this hour; after that one ``"suppressed"`` verdict per hour (so a row can say
    how many were left out) and ``None`` for the rest.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_pairs: int = 10_000) -> None:
        self._clock = clock
        self._max_pairs = max_pairs
        self._lock = threading.Lock()
        self._pairs: dict[tuple[str, str], float] = {}
        self._hour_start = clock()
        self._rows = 0
        self._said = False
        self.suppressed = 0                            # left out this hour
        self.carried = 0                               # left out in an hour that has ended

    def take_carried(self) -> int:
        """How many failures the hour that just ended left out, once; 0 if none or taken."""
        with self._lock:
            count, self.carried = self.carried, 0
        return count

    def seconds_left(self) -> float:
        """Until the current hour ends."""
        with self._lock:
            return max(0.0, HOUR - (self._clock() - self._hour_start))

    def close_if_over(self) -> int:
        """End the hour if it is over and return how many failures it left out (else 0)."""
        with self._lock:
            self._roll(self._clock())
            count, self.carried = self.carried, 0
        return count

    def _roll(self, now: float) -> None:
        if now - self._hour_start >= HOUR:
            self.carried += self.suppressed
            self._hour_start, self._rows, self._said, self.suppressed = now, 0, False, 0

    def allow(self, address: str, name: str) -> Optional[str]:
        now = self._clock()
        with self._lock:
            self._roll(now)
            key = (address, name.lower())
            last = self._pairs.get(key)
            if last is not None and now - last < PAIR_WINDOW:
                return None
            if self._rows >= MAX_FAILURE_ROWS_PER_HOUR:
                self.suppressed += 1
                if self._said:
                    return None
                self._said = True
                return "suppressed"
            if len(self._pairs) >= self._max_pairs:
                self._pairs = {k: t for k, t in self._pairs.items() if now - t < PAIR_WINDOW}
                if len(self._pairs) >= self._max_pairs:
                    self._pairs.pop(next(iter(self._pairs)))
            self._pairs[key] = now
            self._rows += 1
            return "row"
