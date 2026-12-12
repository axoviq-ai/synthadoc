# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Slow down an address that keeps sending credentials the server does not accept.

Keys are long random values, so this is not about guessing. It keeps a flood of wrong keys
from keeping the server busy and from filling the log. The first **20** failures from an
address are free (a program that retries after a key rotation is not an attack); the 21st
starts a wait of 2 seconds, then 4, 8 ... 60. A counter is forgotten after 15 minutes without
a failure. A success never resets it: a script alternating good and bad keys is still a flood.

State is in memory, per process, and bounded. When the table is full, entries that are not
currently waiting go first (oldest first), then the oldest waiting one, so a flood of made-up
addresses cannot push a throttled address out, and a new address is never refused for lack
of room. A restart starts empty.
"""
from __future__ import annotations

import ipaddress
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

FREE_FAILURES = 20
MAX_WAIT = 60.0
RESET_AFTER = 15 * 60.0


@dataclass
class _Entry:
    count: int = 0
    last: float = 0.0
    until: float = 0.0


def _network(address: str) -> str:
    """The key an address is counted under: an IPv6 client usually owns a whole /64 and could
    otherwise rotate through it, so those share one count; an IPv4-mapped one is its IPv4."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class BadKeyLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, max_entries: int = 10_000) -> None:
        self._clock = clock
        self._max = max_entries
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, _Entry]" = OrderedDict()   # least recently failed first

    def retry_after(self, address: str) -> int:
        """Whole seconds this address must wait, 0 when it may go ahead."""
        address = _network(address)
        now = self._clock()
        with self._lock:
            entry = self._entries.get(address)
            if entry is None or now - entry.last > RESET_AFTER:
                return 0
            return max(0, math.ceil(entry.until - now))

    def record_failure(self, address: str) -> None:
        address = _network(address)
        now = self._clock()
        with self._lock:
            entry = self._entries.get(address)
            if entry is None or now - entry.last > RESET_AFTER:
                entry = _Entry()
                if address not in self._entries:
                    self._make_room(now)
            entry.count += 1
            entry.last = now
            entry.until = now + (0.0 if entry.count <= FREE_FAILURES
                                 else min(2.0 ** (entry.count - FREE_FAILURES), MAX_WAIT))
            self._entries[address] = entry
            self._entries.move_to_end(address)

    def _make_room(self, now: float) -> None:
        while len(self._entries) >= self._max:
            victim = next((a for a, e in self._entries.items() if e.until <= now), None)
            if victim is None:
                victim = next(iter(self._entries))
            del self._entries[victim]

    def size(self) -> int:
        with self._lock:
            return len(self._entries)
