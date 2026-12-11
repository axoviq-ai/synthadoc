# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""How old a key is, and a warning before it expires. Nothing here expires a key."""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

from synthadoc.auth.store import AuthStore, KeyRecord

logger = logging.getLogger(__name__)

WARN_WITHIN_DAYS = 14
_DAY = 86400.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def format_age(created_at: datetime, now: datetime) -> str:
    seconds = max(0.0, (now - created_at).total_seconds())
    if seconds >= _DAY:
        return f"{int(seconds // _DAY)}d"
    if seconds >= 3600:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 60)}m"


def days_left(record: KeyRecord, now: datetime, within_days: int = WARN_WITHIN_DAYS) -> Optional[int]:
    """Whole days until an active key with an expiry runs out, when that is within the
    window; otherwise ``None``."""
    if record.expires_at is None or record.status(now) != "active":
        return None
    remaining = (record.expires_at - now).total_seconds()
    return math.ceil(remaining / _DAY) if remaining <= within_days * _DAY else None


def expiring_keys(store: AuthStore, now: datetime, within_days: int = WARN_WITHIN_DAYS) -> list[KeyRecord]:
    return [r for r in store.list_keys() if days_left(r, now, within_days) is not None]


def warn_expiring_keys(wiki_root: Path, now: Optional[datetime] = None) -> int:
    """One WARNING per key that runs out within 14 days. Returns how many. Never raises."""
    now = now or _now()
    try:
        store = AuthStore.open(wiki_root, create=False)
        if store is None:
            return 0
        found = expiring_keys(store, now)
    except Exception as exc:                          # noqa: BLE001 - a warning must not stop the server
        logger.debug("could not check key expiry: %s", exc)
        return 0
    for record in found:
        logger.warning("API key '%s' (%s) expires %s UTC (in %d days). Create a replacement with "
                       "`synthadoc key create` before then.", record.name, record.key_id,
                       f"{record.expires_at:%Y-%m-%d}", days_left(record, now))
    return len(found)


async def watch_expiring_keys(wiki_root: Path, *, interval: float = _DAY,
                              sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                              clock: Callable[[], datetime] = _now) -> None:
    """Warn now and then once a day, until cancelled."""
    while True:
        await asyncio.to_thread(warn_expiring_keys, wiki_root, clock())
        await sleep(interval)
