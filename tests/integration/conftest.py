# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Fixtures shared by the integration tests."""
from __future__ import annotations

import functools

import pytest


@pytest.fixture
def still_throttle_clock(monkeypatch):
    """Sign-in waits are one or two seconds. On a slow runner the next request can arrive after
    the wait is already over, so hold still the clock the throttle reads."""
    from synthadoc.auth import throttle
    monkeypatch.setattr(throttle, "SignInThrottle",
                        functools.partial(throttle.SignInThrottle, clock=lambda: 1000.0))
