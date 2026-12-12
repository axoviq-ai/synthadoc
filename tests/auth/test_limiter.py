# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The per-address limit on wrong keys."""
from synthadoc.auth.limiter import BadKeyLimiter

A, B = "203.0.113.1", "203.0.113.2"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(**kwargs):
    clock = Clock()
    return BadKeyLimiter(clock=clock, **kwargs), clock


def test_twenty_failures_are_free_then_the_wait_doubles_to_a_minute():
    limiter, _ = make()
    for _ in range(20):
        limiter.record_failure(A)
    assert limiter.retry_after(A) == 0
    waits = []
    for _ in range(8):
        limiter.record_failure(A)
        waits.append(limiter.retry_after(A))
    assert waits == [2, 4, 8, 16, 32, 60, 60, 60]


def test_the_wait_runs_out_and_other_addresses_are_unaffected():
    limiter, clock = make()
    for _ in range(21):
        limiter.record_failure(A)
    assert limiter.retry_after(A) == 2 and limiter.retry_after(B) == 0
    clock.now += 2
    assert limiter.retry_after(A) == 0


def test_a_counter_is_forgotten_after_fifteen_minutes():
    limiter, clock = make()
    for _ in range(25):
        limiter.record_failure(A)
    clock.now += 15 * 60 + 1
    assert limiter.retry_after(A) == 0
    limiter.record_failure(A)                      # starts again from one
    assert limiter.retry_after(A) == 0


def test_a_full_table_still_admits_new_addresses_and_evicts_idle_ones_first():
    limiter, _ = make(max_entries=5)
    for _ in range(25):
        limiter.record_failure(A)                  # A is waiting
    for n in range(4):
        limiter.record_failure(f"10.0.0.{n}")      # idle: well under the allowance
    for n in range(50):                            # a flood of fresh addresses
        limiter.record_failure(f"198.51.100.{n}")
    assert limiter.size() <= 5
    assert limiter.retry_after(A) > 0              # the waiting address was not pushed out


def test_when_everyone_is_waiting_the_oldest_waiting_entry_goes():
    limiter, clock = make(max_entries=3)
    for address in ("a", "b", "c"):
        for _ in range(21):
            limiter.record_failure(address)
        clock.now += 0.1
    for _ in range(21):
        limiter.record_failure("d")                # a new address is never refused
    assert limiter.size() == 3
    assert limiter.retry_after("d") > 0
    assert limiter.retry_after("a") == 0           # the oldest was evicted


def test_ipv6_addresses_of_one_network_share_a_count():
    limiter, _ = make()
    for n in range(21):
        limiter.record_failure(f"2001:db8:1:2::{n + 1:x}")        # one client's /64, 21 addresses
    assert limiter.retry_after("2001:db8:1:2:ffff::9") == 2
    assert limiter.retry_after("2001:db8:1:3::1") == 0           # another /64 is untouched


def test_an_ipv4_mapped_address_counts_as_the_ipv4_address():
    limiter, _ = make()
    for _ in range(21):
        limiter.record_failure("::ffff:203.0.113.5")
    assert limiter.retry_after("203.0.113.5") == 2
