# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Slow repeated sign-in failures down without ever locking the real user out."""
from __future__ import annotations

import pytest

from synthadoc.auth.throttle import SignInThrottle


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def throttle(clock):
    return SignInThrottle(clock=clock)


def test_a_first_attempt_is_never_delayed(throttle):
    assert throttle.retry_after("alice", "10.0.0.1") == 0


def test_the_wait_after_each_failure_doubles_up_to_a_minute(throttle, clock):
    waits = []
    for _ in range(9):
        throttle.record_failure("alice", "10.0.0.1")
        waits.append(throttle.retry_after("alice", "10.0.0.1"))
        clock.now += waits[-1]                           # wait it out, then fail again
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60, 60]


def test_the_remaining_time_counts_down_and_then_clears(throttle, clock):
    throttle.record_failure("alice", "10.0.0.1")
    throttle.record_failure("alice", "10.0.0.1")        # a 2 second window
    assert throttle.retry_after("alice", "10.0.0.1") == 2
    clock.now += 0.4
    assert throttle.retry_after("alice", "10.0.0.1") == 2      # rounded up
    clock.now += 1.7
    assert throttle.retry_after("alice", "10.0.0.1") == 0


def test_a_success_resets_that_pair_only(throttle):
    throttle.record_failure("alice", "10.0.0.1")
    throttle.record_failure("bob", "10.0.0.1")
    throttle.record_success("alice", "10.0.0.1")
    assert throttle.retry_after("alice", "10.0.0.1") == 0
    assert throttle.retry_after("bob", "10.0.0.1") > 0


def test_another_address_and_another_name_are_unaffected(throttle):
    for _ in range(5):
        throttle.record_failure("alice", "10.0.0.1")
    assert throttle.retry_after("alice", "10.0.0.1") > 0
    assert throttle.retry_after("alice", "10.0.0.2") == 0          # the real user elsewhere
    assert throttle.retry_after("bob", "10.0.0.1") == 0            # a colleague on the same address


def test_names_are_matched_ignoring_case_and_unknown_names_count_like_known_ones(throttle):
    throttle.record_failure("Alice", "10.0.0.1")
    assert throttle.retry_after("aLICE", "10.0.0.1") > 0
    throttle.record_failure("no-such-user", "10.0.0.1")
    assert throttle.retry_after("no-such-user", "10.0.0.1") == throttle.retry_after("alice", "10.0.0.1")


def test_spraying_many_names_from_one_address_trips_the_address_after_ten_failures(throttle, clock):
    for i in range(10):
        throttle.record_failure(f"user{i}", "10.0.0.9")
    assert throttle.retry_after("fresh-name", "10.0.0.9") == 0        # a shared office is not punished yet
    throttle.record_failure("user10", "10.0.0.9")
    assert throttle.retry_after("fresh-name", "10.0.0.9") == 2
    for i in range(11, 40):
        throttle.record_failure(f"user{i}", "10.0.0.9")
    assert throttle.retry_after("fresh-name", "10.0.0.9") == 60
    assert throttle.retry_after("fresh-name", "10.0.0.10") == 0       # other addresses unaffected


def test_one_name_from_many_addresses_never_locks_the_real_user_out(throttle):
    for i in range(200):
        throttle.record_failure("alice", f"10.1.{i // 250}.{i % 250}")
    assert throttle.account_failures("alice") == 200               # logged, not enforced
    assert throttle.retry_after("alice", "192.0.2.1") == 0


def test_counters_expire_after_fifteen_minutes_without_a_failure(throttle, clock):
    for _ in range(12):
        throttle.record_failure("alice", "10.0.0.1")
    assert throttle.account_failures("alice") == 12
    clock.now += 15 * 60 + 1
    assert throttle.retry_after("alice", "10.0.0.1") == 0
    throttle.record_failure("alice", "10.0.0.1")
    assert throttle.account_failures("alice") == 1
    assert throttle.retry_after("alice", "10.0.0.1") == 1


def test_memory_is_bounded(clock):
    small = SignInThrottle(clock=clock, max_entries=50)
    for i in range(500):
        clock.now += 0.01
        small.record_failure(f"user{i}", f"10.0.{i // 250}.{i % 250}")
    assert small.size() <= 150                                       # pairs, addresses and names, each capped


def test_a_missing_address_is_handled(throttle):
    throttle.record_failure("alice", None)
    assert throttle.retry_after("alice", None) > 0


def test_an_attempt_is_reserved_before_it_is_checked_so_a_burst_cannot_all_pass(throttle):
    assert throttle.begin("alice", "10.0.0.1") == 0          # the first attempt goes ahead ...
    assert throttle.begin("alice", "10.0.0.1") >= 1          # ... and a parallel one already waits


def test_a_success_gives_the_reservation_back(throttle):
    for _ in range(30):                                      # a person signing in again and again
        assert throttle.begin("alice", "10.0.0.1") == 0
        throttle.release("alice", "10.0.0.1")
    assert throttle.retry_after("bob", "10.0.0.1") == 0      # the address was never charged
    assert throttle.account_failures("alice") == 0


def test_a_reservation_that_is_not_released_is_a_failure(throttle):
    throttle.begin("alice", "10.0.0.1")
    assert throttle.account_failures("alice") == 1
    assert throttle.retry_after("alice", "10.0.0.1") >= 1


def test_release_of_nothing_is_harmless(throttle):
    throttle.release("nobody", "10.0.0.1")
    assert throttle.size() == 0
