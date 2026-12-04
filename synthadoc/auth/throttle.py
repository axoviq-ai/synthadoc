# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Slow repeated sign-in failures down. Nothing here ever locks an account.

Two counters decide whether an attempt is made to wait:

* each (user name, address) pair waits ``1, 2, 4 ... 60`` seconds after its 1st, 2nd, 3rd
  ... failure, so guessing one account from one place gets slow at once;
* each address starts waiting only after **10** failures (then ``2, 4 ... 60`` seconds), so
  spraying many names from one place is slowed without punishing a shared office address
  for a few mistyped passwords.

A third count, failures per account across all addresses, is **recorded but never
enforced**: refusing on it would let anyone lock the real user out by failing as them from
somewhere else. Step 9 (rate limits) decides what to do with it.

State is in memory, per process, pruned, and bounded; it starts empty after a restart. A
counter is forgotten after 15 minutes without a failure. The CLI does not use this, so a
lost password can always be recovered on the host.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

RESET_AFTER = 15 * 60.0
MAX_WINDOW = 60.0
ADDRESS_FREE_FAILURES = 10


@dataclass
class _Entry:
    count: int = 0
    last: float = 0.0
    until: float = 0.0


class SignInThrottle:
    def __init__(self, clock: Callable[[], float] = time.monotonic, max_entries: int = 10_000) -> None:
        self._clock = clock
        self._max = max_entries
        self._lock = threading.Lock()
        self._pairs: dict[tuple[str, str], _Entry] = {}
        self._addresses: dict[str, _Entry] = {}
        self._names: dict[str, _Entry] = {}

    @staticmethod
    def _keys(name: str, address: Optional[str]) -> tuple[tuple[str, str], str, str]:
        lowered, where = name.strip().lower(), address or ""
        return (lowered, where), where, lowered

    def _live(self, entry: Optional[_Entry], now: float) -> Optional[_Entry]:
        return entry if entry is not None and now - entry.last <= RESET_AFTER else None

    def retry_after(self, name: str, address: Optional[str]) -> int:
        """Whole seconds this attempt must wait, 0 when it may go ahead."""
        pair, where, _ = self._keys(name, address)
        now = self._clock()
        with self._lock:
            waits = [0.0]
            for entry in (self._live(self._pairs.get(pair), now),
                          self._live(self._addresses.get(where), now)):
                if entry is not None:
                    waits.append(entry.until - now)
        return max(0, math.ceil(max(waits)))

    def record_failure(self, name: str, address: Optional[str]) -> None:
        with self._lock:
            self._count_attempt(name, address)

    def begin(self, name: str, address: Optional[str]) -> int:
        """Ask to make an attempt. Returns the seconds to wait, or 0 and **reserves** the attempt
        as a failure at once, in the same step as the check, so a burst of parallel attempts
        cannot all pass before the first one is judged. Call ``release`` when it succeeds."""
        pair, where, _ = self._keys(name, address)
        now = self._clock()
        with self._lock:
            waits = [0.0]
            for entry in (self._live(self._pairs.get(pair), now),
                          self._live(self._addresses.get(where), now)):
                if entry is not None:
                    waits.append(entry.until - now)
            wait = max(0, math.ceil(max(waits)))
            if wait == 0:
                self._count_attempt(name, address)
            return wait

    def release(self, name: str, address: Optional[str]) -> None:
        """A reserved attempt succeeded: forget that pair and give back the address's and the
        name's share of the reservation (others may still be guessing, so only that share)."""
        pair, where, lowered = self._keys(name, address)
        with self._lock:
            self._pairs.pop(pair, None)
            for table, key, window in ((self._addresses, where, self._address_window),
                                       (self._names, lowered, lambda n: 0.0)):
                entry = table.get(key)
                if entry is None:
                    continue
                entry.count -= 1
                if entry.count <= 0:
                    del table[key]
                else:
                    entry.until = entry.last + window(entry.count)

    @staticmethod
    def _address_window(n: int) -> float:
        return 0.0 if n <= ADDRESS_FREE_FAILURES else min(2.0 ** (n - ADDRESS_FREE_FAILURES), MAX_WINDOW)

    def _count_attempt(self, name: str, address: Optional[str]) -> None:
        pair, where, lowered = self._keys(name, address)
        now = self._clock()
        self._bump(self._pairs, pair, now, lambda n: min(2.0 ** (n - 1), MAX_WINDOW))
        self._bump(self._addresses, where, now, self._address_window)
        self._bump(self._names, lowered, now, lambda n: 0.0)

    def record_success(self, name: str, address: Optional[str]) -> None:
        """Forget that pair's failures (not the address's: others may still be guessing)."""
        pair, _, _ = self._keys(name, address)
        with self._lock:
            self._pairs.pop(pair, None)

    def account_failures(self, name: str) -> int:
        """Failures for this name from every address, for the log. Never enforced."""
        _, _, lowered = self._keys(name, None)
        with self._lock:
            entry = self._live(self._names.get(lowered), self._clock())
            return entry.count if entry is not None else 0

    def size(self) -> int:
        with self._lock:
            return len(self._pairs) + len(self._addresses) + len(self._names)

    def _bump(self, table: dict, key, now: float, window: Callable[[int], float]) -> None:
        entry = self._live(table.get(key), now)
        if entry is None:
            entry = table[key] = _Entry()
        entry.count += 1
        entry.last = now
        entry.until = now + window(entry.count)
        if len(table) > self._max:
            self._prune(table, now)

    def _prune(self, table: dict, now: float) -> None:
        for key in [k for k, e in table.items() if now - e.last > RESET_AFTER]:
            del table[key]
        for key in sorted(table, key=lambda k: table[k].last)[:max(0, len(table) - self._max)]:
            del table[key]
